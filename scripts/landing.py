"""What is left to decide on a finished request: integrate its branch, install the project on this machine, or nothing.

The request itself stays `done`. Only what cannot be derived is stored on it, in `landing`: "install" (the Chief integrated it and
the project is still to be installed) or "closed" (installed, nothing to install, or the user ended it there). Pure: no git, no files.
"""
KINDS = ("feature", "fix", "maintenance")        # the types that leave a branch to integrate
INTEGRATE, INSTALL, CLOSED = "integrate", "install", "closed"
OUTCOMES = {"verify-failed": "finished with the verification failed",      # result of the install -> what ending the request there says
            "unfinished": "finished without completing the verification"}


def candidate(f: dict) -> bool:
    """Could this request still have something to land? Decided without git, so only these requests are looked up."""
    return (f.get("status") == "done" and f.get("kind", "feature") in KINDS and "split" not in f and bool(f.get("path"))
            and f.get("landing") != CLOSED and any(h["event"] == "committed" for h in f.get("history", [])))


def is_open(f: dict) -> bool:
    """Is there still something to do or to decide on this request? `landing` is the missing step, as `step` returned it."""
    return f.get("status") not in ("done", "cancelled") or f.get("landing") in (INTEGRATE, INSTALL)


def outcome(f: dict, last: dict | None) -> str:
    """How the verification of the project's last install left this request, when that is for the user to decide: "verify-failed",
    "unfinished" or "". A request integrated after that install began is not in it: it is simply still to be installed."""
    if f.get("landing") != INSTALL or not last or last.get("state") not in OUTCOMES:
        return ""
    return last["state"] if f.get("landed_at", 0) <= last.get("started", 0) else ""


def _push_pending(f: dict, fin: dict) -> bool:
    """The Chief merged it here and the remote refused the push (`push_failed`), and it is still not on the remote: pushed by hand,
    or along with another request, it is over. A conflict merged by hand is not this."""
    return bool(f.get("push_failed")) and bool(fin.get("unpushed"))


def step(f: dict, fin: dict | None, installable: bool) -> str:
    """"integrate", "install" or "". `fin`: what the request left in git (`chief.request_finish`); None when it is not known."""
    if not candidate(f):
        return ""
    if f.get("landing") == INSTALL:
        return INSTALL if installable else ""
    if fin and fin["exists"] and (not fin["merged"] or _push_pending(f, fin)):
        return INTEGRATE
    return ""
