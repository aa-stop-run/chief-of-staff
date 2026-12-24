"""Did the installed service come up? The project's `verify` command, run by the server after an install until it succeeds twice in a
row or the time runs out: containers take a while to start, and one good answer may come from a process about to die. Never a shell."""
from __future__ import annotations

import os
import subprocess
import tempfile
import time

from dockerstack import _tail
from integrate import _last_line
from junction import _kill_group

GAP_S = 3            # between two attempts
ATTEMPT_S = 10       # the longest one attempt may take
IN_A_ROW = 2         # successes in a row that count as «up»
READ_BYTES = 64000


def attempt(argv: list, cwd, limit: float) -> dict:
    """Run the command once: {rc, output, cut, error}. `cut`: the seconds after which it was stopped, with everything it started
    (0: it ended by itself). `error`: why it could not be run at all."""
    own = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryFile() as log:              # a file, not a pipe: a child left behind would keep a pipe open
        try:
            proc = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **own)
        except (OSError, ValueError) as e:
            return {"rc": None, "output": "", "cut": 0, "error": _last_line(str(e), "error")}
        cut = 0
        try:
            rc = proc.wait(limit)
        except subprocess.TimeoutExpired:
            rc, cut = None, limit
            _kill_group(proc.pid, 0)                   # before the process is reaped: its group still exists
            proc.wait()
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - READ_BYTES))
        return {"rc": rc, "output": log.read(READ_BYTES).decode("utf-8", "replace"), "cut": cut, "error": ""}


def run(argv: list, cwd, timeout: float, attempt=attempt, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Try until IN_A_ROW attempts in a row succeed: {ok, output, once, cut}. When it does not pass, `output` is what the last failed
    attempt said, `cut` the seconds after which that one was stopped (0: it was not), and `once` says the very last attempt did
    succeed but time ran out before the next one could confirm it."""
    end, streak, failed = clock() + timeout, 0, None
    while (left := end - clock()) > 0:
        r = attempt(argv, cwd, min(ATTEMPT_S, left))
        if r["error"]:                                 # e.g. curl is not installed: trying again would not change it
            return {"ok": False, "output": _tail(f"could not run {argv[0]}: {r['error']}"), "once": False, "cut": 0}
        if r["rc"] == 0:
            streak += 1
            if streak == IN_A_ROW:
                return {"ok": True, "output": _tail(r["output"]), "once": False, "cut": 0}
        else:
            streak = 0
            # the last attempt may have only a fraction of a second: cut short and mute, it must not erase the explanation
            if not (failed and r["cut"] and not r["output"].strip() and r["cut"] < ATTEMPT_S):
                failed = r
        if end - clock() <= GAP_S:
            break
        sleep(GAP_S)
    cut = max(1, round(failed["cut"])) if failed and failed["cut"] else 0
    return {"ok": False, "output": _tail(failed["output"]) if failed else "", "once": streak > 0, "cut": cut}
