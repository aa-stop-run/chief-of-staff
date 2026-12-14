"""What is left to decide on a finished request: integrate its branch, install the project on this machine, or nothing.

The request itself stays `done`. Only what cannot be derived is stored on it, in `landing`: "install" (the Chief integrated it and
the project is still to be installed) or "closed" (installed, nothing to install, or the user ended it there). Pure: no git, no files.
"""
KINDS = ("feature", "fix", "maintenance")        # the types that leave a branch to integrate
INTEGRATE, INSTALL, CLOSED = "integrate", "install", "closed"


def candidate(f: dict) -> bool:
    """Could this request still have something to land? Decided without git, so only these requests are looked up."""
    return (f.get("status") == "done" and f.get("kind", "feature") in KINDS and "split" not in f and bool(f.get("path"))
            and f.get("landing") != CLOSED and any(h["event"] == "committed" for h in f.get("history", [])))


def is_open(f: dict) -> bool:
    """Is there still something to do or to decide on this request? `landing` is the missing step, as `step` returned it."""
    return f.get("status") not in ("done", "cancelled") or f.get("landing") in (INTEGRATE, INSTALL)


def _push_pending(f: dict) -> bool:
    """The last integration failed: after a rejected push the branch is merged here, but not on the remote."""
    tried = [h["event"] for h in f["history"] if h["event"] in ("integrated", "integration failed")]
    return bool(tried) and tried[-1] == "integration failed"


def step(f: dict, fin: dict | None, installable: bool) -> str:
    """"integrate", "install" or "". `fin`: what the request left in git (`chief.request_finish`); None when it is not known."""
    if not candidate(f):
        return ""
    if f.get("landing") == INSTALL:
        return INSTALL if installable else ""
    if fin and fin["exists"] and (not fin["merged"] or _push_pending(f)):
        return INTEGRATE
    return ""
