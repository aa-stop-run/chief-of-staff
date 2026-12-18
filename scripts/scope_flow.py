"""Scope check of a new request: the earlier open requests of its project are written for its first worker, and the decision it
writes (`scope.json`) is applied: independent, joined into an open request of the same scope, or held until that one is integrated."""
import atomicio
import scope
from feature_checks import AWAITING, CANCELLED, FAILED, WORKING, FeatureError

OPEN_REQUESTS = "open-requests.md"
DECISION_FILE = "scope.json"
CHECKED_NOTE = "scope already checked: independent"   # the feedback of a phase relaunched after an unusable decision


def held_reason(f: dict) -> str:
    """Why a held request cannot be started or approved: a scope hold waits for requests to be integrated, a split part for the
    parts it follows."""
    if f.get("hold") == "scope":
        return f"this request is waiting for {', '.join(f.get('follows') or [])} to be integrated"
    return "this part is waiting for the part it follows"


class ScopeFlow:
    """`Features` inherits this; it needs `self._scope_check`, `self._landed`, `self._touched`, `self._dir`, `self._lang` and the
    flow's own helpers (`_start`, `_release`, `_log`, `_settle`, `_closed`, `_cur`, `_pipe`, `questions`, `_request_changes`)."""

    def _begin_scope(self, fs: list, f: dict) -> None:
        """Write `open-requests.md` and mark the request as being checked, when the check is on, the request is eligible and an
        earlier open request of the same project exists. Otherwise nothing happens."""
        if not self._scope_check or not scope.eligible(f):
            return
        cands = scope.candidates(f, fs, self._landed)
        if not cands:
            return
        text = scope.render_open_requests(cands, self._touched, self._lang(f))
        atomicio.write_text(self._dir(f["id"]) / OPEN_REQUESTS, text)
        f["scope"] = {"checking": True}

    # ---- applying the worker's decision ----
    def _apply_scopes(self, fs: list) -> bool:
        """Apply the decision of every request whose first worker is checking its scope. Returns whether anything changed."""
        checking = [f for f in fs if (f.get("scope") or {}).get("checking") and f["status"] == WORKING and not f.get("queued")]
        changed = False
        for f in checking:
            if self._apply_scope(fs, f):
                changed = True
        return changed

    def _apply_scope(self, fs: list, f: dict) -> bool:
        path = self._dir(f["id"]) / DECISION_FILE
        decision = scope.read_decision(path)
        if decision is None and not path.exists():
            if self._settle(f) != AWAITING:
                return False                       # still at work (or failed): nothing to apply yet
            self._independent(fs, f, relaunch=False)   # it wrote the phase's artifact without a decision: it found no overlap
            return True
        if decision is None and self._is_active(f["worker_id"]):
            return False                           # unreadable while the worker runs: it may still be writing it
        if decision is None or decision["decision"] == "independent":
            self._independent(fs, f, relaunch=decision is None)
            return True
        cands = {c["id"]: c for c in scope.candidates(f, fs, self._landed)}
        ids = [i for i in decision["requests"] if i in cands]      # a request closed meanwhile is no longer a reason
        if not ids:
            self._independent(fs, f, relaunch=True)
            return True
        wid = f["worker_id"]
        f["scope"] = {"checking": False, "decision": decision["decision"], "requests": ids, "reason": decision["reason"]}
        x = cands[ids[0]]
        if decision["decision"] == "same" and self._pre_build(x):
            self._join(fs, f, x)
        else:
            self._hold(fs, f, [ids[0]] if decision["decision"] == "same" else ids)
        self._release(wid)
        return True

    def _independent(self, fs: list, f: dict, relaunch: bool) -> None:
        """No overlap: the check is over. With `relaunch` (the worker stopped for a decision that cannot be used) the phase starts
        again without the scope block."""
        f["scope"] = {"checking": False, "decision": "independent"}
        self._log(f, "scope checked", f["stage"], "independent")
        if not relaunch:
            return
        self._release(f["worker_id"])
        f.update(worker_id="", worker_name="")
        try:
            self._start(fs, f, CHECKED_NOTE)
        except FeatureError as e:
            f["status"] = FAILED
            self._log(f, "failed", f["stage"], str(e))

    def _pre_build(self, x: dict) -> bool:
        """X has not reached its implementation yet: its step comes before the first build step of its pipeline."""
        steps = self._pipe(x)[0].steps
        build = next((i for i, s in enumerate(steps) if s.get("phase") == "build"), None)
        cur = self._cur(x)
        if build is None or cur not in steps:
            return False
        return steps.index(cur) < build

    def _join(self, fs: list, f: dict, x: dict) -> None:
        """The new request asks for what X asks: its description is added to X and it is closed, pointing at X."""
        from features import MAX_DESC   # features imports this module: the constant is read when it runs
        addition = f"Added by request «{f['title']}» ({f['id']}): {f['desc']}"
        x["desc"] = (x["desc"] + "\n\n" + addition)[:MAX_DESC]
        if x["status"] == AWAITING and not x.get("held") and self.questions(x["id"]) == [] and self._pre_build(x):
            try:
                self._request_changes(fs, x, addition, f"scope added by {f['id']}")
            except FeatureError as e:
                x["status"] = FAILED
                self._log(x, "failed", x["stage"], str(e))
        elif not x.get("held"):
            x.setdefault("pending_additions", []).append(addition)
        self._log(x, "scope added", x["stage"], f["id"])
        f.update(status=CANCELLED, closed=self._closed(), joined_into=x["id"])
        self._log(f, "joined into", f["stage"], x["id"])

    def _hold(self, fs: list, f: dict, xs: list) -> None:
        """The new request would change what the requests in `xs` change: it waits, without a worker, until they are integrated."""
        f.update(held=True, hold="scope", follows=list(xs), status=AWAITING, worker_id="", worker_name="")
        self._log(f, "held", f["stage"], f"waiting for {', '.join(xs)} to be integrated")

    # ---- additions stored on a request that was at work ----
    def _take_additions(self, f: dict) -> str:
        """The additions stored on `f`, separated by a blank line; they are removed. Empty when there are none."""
        return "\n\n".join(f.pop("pending_additions", None) or [])

    def _apply_additions(self, fs: list, f: dict) -> bool:
        """X's phase has just ended: when it left no open questions the stored additions relaunch it (instead of moving on).
        Without a readable `questions.json` (or with questions) they stay stored and go with the user's next relaunch."""
        if not f.get("pending_additions") or f.get("held") or f["status"] != AWAITING or self._checking(f):
            return False
        step = self._cur(f)
        if step is None or step["type"] == "check" or self.questions(f["id"]) != []:
            return False
        try:
            self._request_changes(fs, f, self._take_additions(f), "scope added")
        except FeatureError as e:
            f["status"] = FAILED
            self._log(f, "failed", f["stage"], str(e))
        return True

    def _ends_check(self, f: dict) -> bool:
        """The step that just finished is a check (a validation of the plan or the concept, or the code review), not a worker."""
        step = self._cur(f)
        return bool(self._checking(f)) or (step is not None and step["type"] == "check")
