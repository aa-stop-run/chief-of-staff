"""«Integrate» on a finished request: the plan, the junction test it may need first, the user's confirmation. `Features` inherits
these methods. What may happen is decided by `junction.decide` alone, computed again at the confirmation, so the barrier does not
depend on what the page sends. Nothing here waits for a test: it is started or checked, and its result arrives by `junction_update`."""
from __future__ import annotations

import time
from collections import namedtuple

import junction
import landing
from feature_checks import DONE, FeatureError

_CHANGED = "the project changed since the plan was shown: look at the new plan before confirming"
_NOTES = {"not-needed": junction.NOTE_NOT_NEEDED, "no-command": junction.NOTE_NO_COMMAND, "passed": junction.NOTE_PASSED}
_ALLOWED = ("passed", "not-needed", "no-command", "push")       # integrates on a normal confirmation
_EVENTS = {"passed": "junction test passed", "failed": "junction test failed", "not-run": "junction test did not run",
           "cancelled": "junction test cancelled", "conflict": "junction conflict", "stale": "junction test out of date"}
_Now = namedtuple("_Now", "state heads entry error rec")


def _result_words(rec: dict) -> str:
    """The result in the history: its numbers, or why there is none."""
    n = rec.get("numbers")
    if n:
        return f"{n['failed'] + n['errors']} failed, {n['passed']} passed"
    if rec.get("files"):
        return ", ".join(rec["files"][:5])
    return rec.get("reason") or (f"exit code {rec['code']}" if rec.get("code") is not None else "")


def _commits(rec: dict) -> str:
    return f"{str(rec.get('into_head', ''))[:10]} + {str(rec.get('branch_head', ''))[:10]}"


class JunctionFlow:
    # ---- integrate: merge the branch, push, clean up, after the user's confirmation of the exact plan ----
    def _plan_of(self, f: dict) -> dict:
        return self._integrator(f["path"], self._dir(f["id"]) / "work", f"feat/{f['id']}", None)

    def _junction_now(self, f: dict, plan: dict) -> _Now:
        """What the junction test says about the commits this plan describes."""
        ex = plan.get("expect") or {}
        now = {"into": ex.get("into"), "into_head": ex.get("head"), "branch_head": ex.get("branch_head")}
        entry, error = self._tests_entry(f["project"])
        rec = f.get("junction") or {}
        lacks = junction.behind(f["path"], now["branch_head"], now["into_head"]) if plan.get("ok") and plan.get("mode") == "merge" else None
        return _Now(junction.decide(plan, entry, error, lacks, rec, now), now, entry, error, rec)

    @staticmethod
    def _why_not(j: _Now) -> str:
        if j.state == "invalid":
            return j.error
        if j.state == "conflict":
            return junction.WHY_CONFLICT.format(", ".join(j.rec.get("files") or []))
        return junction.WHY.get(j.state, "")

    def integrate_plan(self, fid: str, again: bool = False, anyway: bool = False) -> dict:
        """What «Integrate» would do for a finished request; nothing is changed in the project. When the junction has to be tested
        first the test starts (or is already running) and the answer is {"testing": True}: the result appears on the card.

        `again`: test once more after a result that was not green. `anyway`: the plan of integrating in spite of such a result."""
        with self._lock:
            fs = self._load()
            f = self._integrable(self._get(fs, fid))
            plan = self._plan_of(f)
            if self._junctions is None:
                return plan
            j = self._junction_now(f, plan)
            if anyway and j.state not in junction.IGNORABLE:
                raise FeatureError("the junction test result cannot be ignored now: reload the page")
            if j.state == "testing":
                return {"testing": True}
            if j.state == "start" or (again and j.state in junction.IGNORABLE):
                self._start_junction(fs, f, j)
                return {"testing": True}
            tag = {"state": j.state, "run": j.rec.get("run") or "", "anyway": bool(anyway)}
            why = "" if anyway else self._why_not(j)
            notes = [junction.NOTE_ANYWAY] if anyway else [_NOTES[j.state]] if j.state in _NOTES else []
            if j.state == "push" and j.heads["into_head"] != j.rec.get("merged_head"):
                notes = [junction.NOTE_PUSH]
            return {**plan, "ok": plan["ok"] and not why, "problems": [*plan["problems"], *([why] if why else [])], "notes": notes,
                    "expect": {**plan["expect"], "junction": tag}}

    def _start_junction(self, fs: list, f: dict, j: _Now) -> None:
        job = {"fid": f["id"], "title": f["title"], "path": f["path"], "branch": f"feat/{f['id']}", **j.heads, **j.entry, "dir": str(self._dir(f["id"]))}
        try:
            rec = self._junctions.start(job)
        except junction.Busy as e:
            if e.fid == f["id"]:
                raise FeatureError("the previous test of this request is still ending: try again in a moment") from e
            raise FeatureError(f"the junction test of «{e.title}» is running in this project: wait for it or cancel it") from e
        f["junction"] = rec
        self._log(f, "junction test started", f["stage"], _commits(rec))
        if rec["state"] not in junction.TESTING:                    # it could not even start
            self._log(f, _EVENTS[rec["state"]], f["stage"], _result_words(rec))
        self._save(fs)

    def integrate(self, fid: str, expect: dict, anyway: bool = False) -> dict:
        """The user confirmed the plan they were shown (`expect` is that plan's state): do it. Raises FeatureError with the reason
        when it could not; the history records both outcomes. Never starts a test."""
        with self._lock:
            fs = self._load()
            f = self._integrable(self._get(fs, fid))
            if self._junctions is not None:
                expect = self._pass_barrier(f, expect, anyway)
            res = self._integrator(f["path"], self._dir(fid) / "work", f"feat/{fid}", expect)
            if anyway and res.get("merged"):
                rec = f.get("junction") or {}
                self._log(f, "integrated despite the junction test", f["stage"], f"{rec.get('state', '')} ({_result_words(rec)}) · {_commits(rec)}")
            if res["ok"]:
                self._log(f, "integrated", f["stage"], "; ".join(res["steps"]))
                f["landing"] = landing.INSTALL if self._installable(f["path"]) else landing.CLOSED
                f["landed_at"] = time.time()
                f.pop("push_failed", None)
                f.pop("junction", None)
            else:
                if res.get("push_failed"):
                    f["push_failed"] = True        # merged here, not on the remote: the push can be retried
                    if self._junctions is not None and res.get("merged"):       # a later push of anything else was not tested
                        f["junction"] = {"merged_head": res.get("head", "")}
                done = ("; ".join(res["steps"]) + "; ") if res["steps"] else ""
                self._log(f, "integration failed", f["stage"], done + res["error"])
            self._save(fs)
            if not res["ok"]:
                raise FeatureError(res["error"])
            return f

    def _pass_barrier(self, f: dict, expect: dict, anyway: bool) -> dict:
        """The confirmation against the junction test as it is now: the integrator's own `expect`, or FeatureError."""
        expect = dict(expect) if isinstance(expect, dict) else {}
        tag = expect.pop("junction", None)
        plan = self._plan_of(f)
        j = self._junction_now(f, plan)
        if j.state == "problems":                   # not left to the integrator: it plans again, and they may be gone by then
            why = "; ".join(plan["problems"])
            raise FeatureError(why or _CHANGED)
        if j.state not in (junction.IGNORABLE if anyway else _ALLOWED):
            raise FeatureError(self._why_not(j) or _CHANGED)
        if tag != {"state": j.state, "run": j.rec.get("run") or "", "anyway": anyway}:
            raise FeatureError(_CHANGED)
        return expect

    def _integrable(self, f: dict) -> dict:
        if f["status"] != DONE:
            raise FeatureError("only a finished request can be integrated")
        if not self._integrator or not f.get("path"):
            raise FeatureError("this request's project folder is not known")
        if not any(h["event"] == "committed" for h in f["history"]):
            raise FeatureError("the pipeline did not commit this request: there is nothing to integrate")
        return f

    # ---- the test while it runs ----
    def cancel_junction(self, fid: str) -> dict:
        with self._lock:
            fs = self._load()
            f = self._get(fs, fid)
            rec = f.get("junction") or {}
            if self._junctions is None or rec.get("state") not in junction.TESTING:
                raise FeatureError("no junction test is running for this request")
            f["junction"] = self._ended(rec, {"state": "cancelled", "ended": time.time()})
            self._log(f, _EVENTS["cancelled"], f["stage"], _commits(rec))
            self._save(fs)
            self._junctions.cancel(fid)
            return f

    def _drop_junction(self, f: dict) -> None:
        """The request is ending or being cleaned up: stop its test and forget the result (the caller saves)."""
        rec = f.pop("junction", None) or {}
        if self._junctions is not None and rec.get("state") in junction.TESTING:
            self._junctions.cancel(f["id"])

    @staticmethod
    def _ended(rec: dict, patch: dict) -> dict:
        return {k: v for k, v in {**rec, **patch}.items() if (k not in junction.PRIVATE and v is not None) or k == "numbers"}

    def junction_update(self, fid: str, run: str, patch: dict) -> bool:
        """From the test's thread. False: the request no longer wants this run (cancelled, cleaned up, another run)."""
        with self._lock:
            fs = self._load()
            f = next((x for x in fs if x["id"] == fid), None)
            rec = (f or {}).get("junction") or {}
            if rec.get("run") != run or rec.get("state") not in junction.TESTING:
                return False
            self._apply_junction(f, patch)
            self._save(fs)
            return True

    def _apply_junction(self, f: dict, patch: dict) -> None:
        rec = {**f["junction"], **patch}
        if rec["state"] in junction.TESTING:
            f["junction"] = rec
            return
        f["junction"] = self._ended(f["junction"], patch)
        words = _result_words(rec)
        self._log(f, _EVENTS[rec["state"]], f["stage"], f"{words} · {_commits(rec)}" if words else _commits(rec))

    def recover_junctions(self) -> None:
        """At start-up: the tests the previous server left half-way did not run. One whose server is still alive is left alone."""
        if self._junctions is None:
            return
        with self._lock:
            fs, changed = self._load(), False
            for f in fs:
                rec = f.get("junction") or {}
                patch = junction.recover(rec, f.get("path") or "") if rec.get("state") in junction.TESTING else None
                if patch:
                    self._apply_junction(f, patch)
                    changed = True
            if changed:
                self._save(fs)
