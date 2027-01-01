"""A phase whose worker stopped at an API error (the connection was lost, the server was overloaded): wait, start it again, give up.

Without this the session stays open with nothing to do and its card says «working» for ever. The error is read from the end of the
worker's log (`apierror.tail_error`). A temporary one restarts the phase after API_WAITS_S; one that a retry does not help, or one
too many, fails the request with the reason. A publication or promotion may have run in part: it is never repeated by itself and its
session is left alone. A usage limit is not one of these errors: it has its own restart (`Features.auto_resume`), except on a
publication or promotion, which fails here in the same way (`_fail_at_limit`; `api_error` with the kind «limit»).
"""
from datetime import datetime, timedelta

import pipelines
import workerlog
from feature_checks import FAILED, WORKING, FeatureError, _now

API_WAITS_S = (60, 300, 900)      # one wait per restart, counted from the error that caused it
LOGIN_GRACE_S = 60                # an expired login: how long another Claude account has to take the phase before it fails
GIVE_UP_EVENTS = {"final": "API error: a retry does not help", "exhausted": "API error: not restarted again",
                  "limit": "usage limit: not repeated, check what already ran",
                  "unsafe": "API error: not repeated, check what already ran"}


def _due(holder: dict, now: datetime) -> bool:
    wait = holder.get("api_wait")
    return bool(wait) and holder.get("status") == WORKING and datetime.fromisoformat(wait["until"]) <= now


def _wait(wid: str, err: dict, used: int) -> dict:
    until = datetime.fromisoformat(err["at"]) + timedelta(seconds=API_WAITS_S[used])
    return {"worker": wid, "at": err["at"], "until": until.isoformat(timespec="seconds"), "n": used + 1, "of": len(API_WAITS_S), "wait_s": API_WAITS_S[used],
            "text": err["text"]}


def _verdict(err: dict, used: int) -> str:
    """"" when the error is worth another try, else why it is not."""
    return "final" if not err["temporary"] else "exhausted" if used >= len(API_WAITS_S) else ""


class ApiRetryFlow:
    """The part of `Features` that deals with API errors (it uses its state, its lock and its launches)."""

    def _api_stop(self, wid: str) -> "dict | None":
        """The error a worker is stopped at. None when it works (itself or a sub-agent it started), waits for the user or for a usage
        limit, or carried on."""
        if not self._api_error or not wid or self._is_busy(wid) or self._background(wid) or self._asking(wid) \
                or (self._limit and self._limit(wid)):
            return None
        return self._api_error(wid)

    def _risky(self, f: dict) -> bool:
        return (self._cur(f) or {}).get("mode") in pipelines.RISKY_MODES

    def never_repeated(self, f: dict) -> bool:
        """Is the request at a publication or promotion? The Chief never starts that phase again by itself."""
        return self._risky(f)

    def _lost_login(self, wid: str) -> bool:
        return bool(self._accounts and self._accounts.lost_login(wid))

    @staticmethod
    def _forget_api_error(f: dict) -> None:
        for key in ("api_wait", "api_retries", "api_error"):
            f.pop(key, None)

    def _note_api_errors(self, fs: list, now: "datetime | None" = None) -> bool:
        """Remember which requests stopped at an API error and until when they wait; fail those that must not be repeated."""
        if not self._api_error or not self._live_known():        # the sessions cannot be read: nothing is judged, a wait stays
            return False
        now, changed = now or datetime.now(), False
        for f in fs:
            wid, err = f.get("worker_id", ""), None
            # a session that has just gone on still ends in the old error: a moment, until it writes
            if f["status"] == WORKING and not f.get("queued") and not self._just_continued(f) and not self._has_result(f):
                err = self._api_stop(wid)
            if not err:
                changed = f.pop("api_wait", None) is not None or changed
                continue
            used = f.get("api_retries", 0)
            why = "unsafe" if self._risky(f) else _verdict(err, used)
            if why == "final" and self._lost_login(wid) and now < datetime.fromisoformat(err["at"]) + timedelta(seconds=LOGIN_GRACE_S):
                continue                                         # `switch_accounts` looks at it first
            if why:
                self._api_give_up(f, err, why)
                changed = True
                continue
            old, new = f.get("api_wait") or {}, _wait(wid, err, used)
            if old == new:
                continue
            if (old.get("worker"), old.get("at")) != (wid, err["at"]):
                self._log(f, "waiting after an API error", f["stage"],
                          f"try {new['n']} of {len(API_WAITS_S)} in {new['wait_s'] // 60} min: {err['text']}")
            f["api_wait"], changed = new, True
        return changed

    def _api_give_up(self, f: dict, err: dict, kind: str) -> None:
        wid = f.get("worker_id", "")
        f.pop("api_wait", None)
        f.pop("profile", None)
        f["status"] = FAILED
        f["api_error"] = {"worker": wid, "text": err["text"], "kind": kind}
        self._log(f, GIVE_UP_EVENTS[kind], f["stage"], err["text"])
        # Left open: a promotion may have a deploy in the background; a login may still move to another account, which ends it itself.
        if kind != "unsafe" and not self._lost_login(wid):
            self._release(wid)

    def _fail_at_limit(self, f: dict, notice: "dict | None") -> bool:
        """Fail a publication or promotion whose worker is at a usage limit, once per worker. Its session is left open, because part of
        the work may still be running; a result already written wins. Returns whether the request changed."""
        wid = f.get("worker_id", "")
        if not notice or self._has_result(f) or (f.get("api_error") or {}).get("worker") == wid:
            return False
        f.pop("api_wait", None)
        f.pop("profile", None)
        f["status"] = FAILED
        at = notice.get("resume_at")       # local time: sent with its zone, because the browser may be in another one
        until = datetime.fromisoformat(at).astimezone().isoformat() if at else None
        f["api_error"] = {"worker": wid, "text": notice.get("text", ""), "kind": "limit", "until": until}
        self._log(f, GIVE_UP_EVENTS["limit"], f["stage"], notice.get("kind", "session"))
        return True

    def _close_unsafe(self, f: dict) -> None:
        """Before «Try again» on a publication or promotion left open: refuse while its session works, else end it. Never two at once."""
        wid, error = f.get("worker_id", ""), f.get("api_error") or {}
        if error.get("kind") not in ("unsafe", "limit") or error.get("worker") != wid:
            return
        if self._is_busy(wid):
            raise FeatureError("the previous session is working again: wait for it, or cancel the request")
        self._release(wid)

    def _note_question_error(self, e: dict) -> bool:
        """Does this question wait to be asked again? If not it has failed, and it keeps the error as the reason, when there is one."""
        if self._api_error and self._background(e["worker_id"]) and self._api_error(e["worker_id"]):
            e.pop("api_wait", None)                              # a sub-agent still works for it: it has neither stopped nor failed
            return True
        err, used = self._api_stop(e["worker_id"]), e.get("api_retries", 0)
        why = _verdict(err, used) if err else ""
        if err and not why:
            e["api_wait"] = _wait(e["worker_id"], err, used)
            return True
        e.pop("api_wait", None)
        if err:
            e["api_error"] = {"worker": e["worker_id"], "text": err["text"], "kind": why}
        return False

    def api_retry_due(self, now: "datetime | None" = None) -> bool:
        """Is any wait over? Only reads: the caller then looks at the sessions again before anything is restarted."""
        now = now or datetime.now()
        with self._lock:
            return any(_due(x, now) for f in self._load() for x in (f, *f.get("qa", [])))

    def retry_api_errors(self, now: "datetime | None" = None) -> list:
        """Start again the phases and questions whose wait is over. The log, the result and the session are read again first: a worker
        that carried on, finished or asks something is left alone. Each try is saved before and after its launch: whatever fails later,
        a worker that was launched is known and its try is counted. Returns the request ids («<id>#<n>» for a question)."""
        if not self._api_error or not self._live_known():
            return []
        now, restarted = now or datetime.now(), []
        with self._lock:
            fs = self._load()
            dirty = self._note_api_errors(fs, now)
            for f in fs:
                dirty = self._settle_qa(f) or dirty
                if _due(f, now) and not self._risky(f):
                    if self._api_restart(fs, f):
                        restarted.append(f["id"])
                for e in f.get("qa", []):
                    if _due(e, now):
                        if self._api_ask_again(fs, f, e):
                            restarted.append(f"{f['id']}#{e['n']}")
            if dirty:
                self._save(fs)
        return restarted

    def _api_restart(self, fs: list, f: dict) -> bool:
        """The same phase, with the same instructions. The old session ends first: two workers must not write to the same files."""
        f["api_retries"] = f.get("api_retries", 0) + 1
        f.pop("api_wait", None)
        self._log(f, "restarted after an API error", f["stage"], f"try {f['api_retries']} of {len(API_WAITS_S)}")
        self._save(fs)
        self._release(f.get("worker_id", ""))
        try:
            if self._checking(f):
                self._start_subcheck(fs, f, self._checking(f))
            else:
                self._start(fs, f, self._pending_feedback(f))
        except Exception as e:  # noqa: BLE001 - one request that cannot start must not lose what was done for the others
            text = workerlog.clean(str(e))
            f["status"] = FAILED
            f["api_error"] = {"worker": f.get("worker_id", ""), "text": text, "kind": "launch"}
            self._log(f, "API restart failed", f["stage"], text)
            self._save(fs)
            return False
        self._save(fs)
        return not f.get("queued")                               # its model has no free slot: it waits its turn

    def _api_ask_again(self, fs: list, f: dict, e: dict) -> bool:
        e["api_retries"] = e.get("api_retries", 0) + 1
        e.pop("api_wait", None)
        self._save(fs)
        self._release(e["worker_id"])
        try:
            w = self._launch_question(f, e["n"], e["q"])
        except Exception as err:  # noqa: BLE001 - one question that cannot start must not lose what was done for the others
            e.update(status="failed", api_error={"worker": e["worker_id"], "text": workerlog.clean(str(err)), "kind": "launch"})
            self._save(fs)
            return False
        e.update(worker_id=w["id"], worker_name=w.get("name", ""), launched=_now())
        self._save(fs)
        return True
