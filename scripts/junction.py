"""The junction test: before «Integrate», the target and the request's branch are merged in a throw-away worktree and the project's
whole suite runs there. The pipeline tested the branch as it left the target; if the target has moved on since, two changes that
pass alone may break something together.

Run by the server, never by a worker, in the background, one test per project:

- `decide` is the one rule for what may happen to a request (used by the plan, the confirmation and the card);
- `Junctions.start` merges with `combine.run` in `state/features/<id>/junction/`, checks that the merge's parents are the two
  commits of the plan and runs the project's command through `testslot.py`; the outcome goes to `on_update`;
- `recover` settles, at start-up, a test that the previous server left half-way.

The command is the project's own, from projects.json (`tests`: {"<project>": {"command": ..., "timeout": 3600}}): read on every
use, run without a shell, never written by the dashboard. The project's checkout, its branches and the remote are never touched."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import combine
import home as homemod
import projcommand
import testnumbers
import testslot
from integrate import _git
from projectview import redact

TEST_TIMEOUT, MAX_TEST_TIMEOUT = 3600, 7200
TESTING = ("preparing", "waiting", "running")
IGNORABLE = ("failed", "not-run", "cancelled")          # results the user may integrate in spite of
FINAL = ("passed", *IGNORABLE, "conflict")
FOLDER = "junction"
LINUX = sys.platform.startswith("linux")
STEP_S = 0.2                    # how soon the end of the suite, or a cancel, is noticed
LOG_HEAD = 200                  # lines of the log looked at for «could not start the command»
NOT_STARTED = "[testslot] could not start the command:"
PRIVATE = ("pid", "pid_start", "worktree", "owner", "owner_start")      # only for `recover`: never on the page
# what a service manager sets for the server itself: a suite that sees them may behave as if it were the service
SERVICE_VARS = ("INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID", "MANAGERPID", "NOTIFY_SOCKET", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE")

CFG_UNREADABLE = "projects.json cannot be read: fix it before integrating"
CFG_NOT_OBJECT = "the tests entry in projects.json must be an object with one entry per project"
NOTE_NOT_NEEDED = "the target has no new commits: the branch was already tested as it is"
NOTE_NO_COMMAND = "the junction was not tested: this project has no test command in projects.json"
NOTE_PUSH = "this combination was not tested"
NOTE_PASSED = "the junction test passed on exactly these commits"
NOTE_ANYWAY = "you are integrating in spite of the junction test"
WHY = {"failed": "the junction test failed: test again, or integrate anyway",
       "not-run": "the junction test did not run: test again, or integrate anyway",
       "cancelled": "the junction test was cancelled: test again, or integrate anyway",
       "unknown": "could not tell whether the target has new commits (git failed)",
       "start": "the junction was not tested on these commits: open the plan again",
       "testing": "the junction is being tested: wait for the result"}
WHY_CONFLICT = "the branch conflicts with the target and has to be merged by hand: {0}"
MESSAGES = (CFG_UNREADABLE, CFG_NOT_OBJECT, NOTE_NOT_NEEDED, NOTE_NO_COMMAND, NOTE_PUSH, NOTE_PASSED, NOTE_ANYWAY, *WHY.values(), WHY_CONFLICT)


class Busy(Exception):
    """Another junction test is running in this project."""

    def __init__(self, fid: str, title: str):
        super().__init__(title)
        self.fid, self.title = fid, title


# ---------------------------------------------------------------- configuration
def read_entry(home, name: str) -> tuple[dict, str]:
    """({command, timeout}, ''), ({}, '') when the project has no test command, or ({}, reason). Strict on purpose: a file that
    cannot be read must not look like «no test command», which would lift the barrier (`home.read_config` falls back to the example)."""
    try:
        cfg = json.loads(homemod.config_path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError):
        return {}, CFG_UNREADABLE
    if not isinstance(cfg, dict):
        return {}, CFG_UNREADABLE
    if "tests" not in cfg:
        return {}, ""
    if not isinstance(cfg["tests"], dict):
        return {}, CFG_NOT_OBJECT
    if name in cfg["tests"] and not cfg["tests"][name]:            # written but empty: a mistake, not «no command»
        return {}, projcommand.invalid("tests", projcommand.NO_OBJECT)
    return projcommand.entry_for(cfg, "tests", name, TEST_TIMEOUT, MAX_TEST_TIMEOUT)


# ---------------------------------------------------------------- decision
def heads(repo, branch: str) -> dict:
    """What a result is about: the target branch and the two commits being joined."""
    return {"into": _git(repo, "branch", "--show-current")[1], "into_head": _git(repo, "rev-parse", "HEAD")[1],
            "branch_head": _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[1]}


def behind(repo, branch_head: str, into_head: str) -> "int | None":
    """How many commits of the target the branch lacks; None when git cannot say."""
    rc, n, _ = _git(repo, "rev-list", "--count", f"{branch_head}..{into_head}")
    return int(n) if rc == 0 and n.isdigit() else None


def command_id(argv: list) -> str:
    return hashlib.sha256(json.dumps(argv, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _same_heads(rec: dict, now: dict) -> bool:
    return all(rec.get(k) == now.get(k) for k in ("into", "into_head", "branch_head"))


def fresh(rec: dict, now: dict, cid: str) -> bool:
    """Is the result about exactly these commits and this command?"""
    return _same_heads(rec, now) and rec.get("command_id") == cid


def decide(plan: dict, entry: dict, error: str, behind_by: "int | None", rec: "dict | None", now: dict) -> str:
    """What the request's integration is at: testing | problems | push | not-needed | unknown | invalid | no-command | the
    state of a result that still holds (passed, failed, not-run, cancelled, conflict) | start (a test is needed)."""
    rec = rec or {}
    if rec.get("state") in TESTING:
        return "testing"
    if not plan.get("ok"):
        return "problems"
    if plan.get("mode") == "push":
        return "push"
    if behind_by is None:
        return "unknown"
    if behind_by == 0:
        return "not-needed"
    if error:
        return "invalid"
    if not entry:
        return "no-command"
    if rec.get("state") in FINAL and fresh(rec, now, command_id(entry["command"])):
        return rec["state"]
    return "start"


def view(rec: "dict | None", now: dict, entry: dict, error: str) -> "dict | None":
    """The record for the card: without process data, and saying whether the result still holds."""
    if not rec or not rec.get("run"):
        return None
    out = {k: v for k, v in rec.items() if k not in PRIVATE and k != "command_id"}
    if rec["state"] in TESTING:
        stale = False
    elif rec["state"] == "stale":
        stale = True
    elif error:                                     # the command cannot be read: only the commits can be compared
        stale = not _same_heads(rec, now)
    else:
        stale = not (entry and fresh(rec, now, command_id(entry["command"])))
    return {**out, "stale": stale, "config_error": error}


# ---------------------------------------------------------------- processes
def _proc_stat(pid) -> list:
    """The fields of /proc/<pid>/stat after the name (which may hold spaces and parentheses); [] when it cannot be read."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            stat = f.read()
        return stat[stat.rindex(b")") + 2:].decode("ascii").split()
    except (OSError, ValueError, TypeError):
        return []


def process_start(pid) -> "str | None":
    """When a process started, which with its pid identifies it (a pid alone is reused). None without /proc, for a process that
    does not exist and for one that has ended and only waits for its parent."""
    f = _proc_stat(pid) if LINUX else []
    return f[19] if len(f) > 19 and f[0] != "Z" else None           # field 22 of the file; the name was the 2nd


def _group_alive(pid: int) -> bool:
    if LINUX:
        for p in os.listdir("/proc"):
            f = _proc_stat(p) if p.isdigit() else []
            if len(f) > 2 and f[2] == str(pid) and f[0] != "Z":
                return True
        return False
    try:
        os.killpg(pid, 0)
        return True
    except OSError:
        return False


def _signal_group(pid: int, sig) -> None:
    try:
        os.killpg(pid, sig)
    except OSError:
        pass


def _kill_group(pid: int, after_s: float) -> None:
    """End a process started in its own session and everything it started there: politely, then for good."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return
    if not _group_alive(pid):
        return
    _signal_group(pid, signal.SIGTERM)
    end = time.monotonic() + after_s
    while time.monotonic() < end:
        if not _group_alive(pid):
            return
        time.sleep(0.05)
    _signal_group(pid, signal.SIGKILL)
    end = time.monotonic() + after_s
    while _group_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)


def clean_env(env=None) -> dict:
    """The server's environment without what belongs to the service or to the Chief."""
    return {k: v for k, v in (os.environ if env is None else env).items() if k.upper() not in SERVICE_VARS and not k.upper().startswith("CHIEF_")}


def _is_junction(path) -> bool:
    name = Path(path).name if path else ""
    return name == FOLDER or name.startswith(FOLDER + "-")


def recover(rec: dict, repo, kill_after_s: float = 5.0) -> "dict | None":
    """A test found half-way at start-up: end what is left of it and say it did not run. None, touching nothing, when the server
    that started it is still alive (a second Chief on the same folder with another port)."""
    owner_start = rec.get("owner_start")
    if owner_start and process_start(rec.get("owner")) == owner_start:
        return None
    patch = {"state": "not-run", "reason": "restart", "ended": time.time()}
    pid = rec.get("pid")
    if pid and not LINUX:                                   # the process cannot be told from another with the same pid
        return {**patch, "detail": "orphan"}
    if pid and rec.get("pid_start") and process_start(pid) == rec["pid_start"]:
        _kill_group(int(pid), kill_after_s)
    if _is_junction(rec.get("worktree")):
        combine.remove(str(repo), rec["worktree"])
    return patch


# ---------------------------------------------------------------- the runner
class _Run:
    def __init__(self, job: dict):
        self.job, self.id = job, secrets.token_hex(4)
        self.stop, self.done = threading.Event(), threading.Event()
        self.pid, self.worktree = None, ""


class Junctions:
    """One junction test at a time per project. `on_update(request id, run id, patch) -> bool` stores what happens; False means the
    request no longer wants this run. It is never called with this object's lock held (the caller has a lock of its own)."""

    def __init__(self, home, on_update, poll_s: float = 2.0, slot_poll_s: float = 5.0, kill_after_s: float = 5.0,
                 status=testslot.status, combine_run=combine.run, spawn=threading.Thread):
        self.home, self._on_update = Path(home), on_update
        self._poll_s, self._slot_poll_s, self._kill_after_s = poll_s, slot_poll_s, kill_after_s
        self._status, self._combine, self._spawn = status, combine_run, spawn
        self._lock = threading.Lock()
        self._busy: dict = {}               # project folder -> _Run
        self._last: dict = {}               # request id -> _Run (tests wait on it)

    @staticmethod
    def _key(path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def busy(self, path) -> "dict | None":
        with self._lock:
            run = self._busy.get(self._key(path))
        return {"fid": run.job["fid"], "title": run.job["title"]} if run else None

    def start(self, job: dict) -> dict:
        """job: {fid, title, path, branch, into, into_head, branch_head, command, timeout, dir}. Returns the first record."""
        key, run = self._key(job["path"]), _Run(job)
        with self._lock:
            other = self._busy.get(key)
            if other:
                raise Busy(other.job["fid"], other.job["title"])
            self._busy[key] = self._last[job["fid"]] = run
        rec = {"run": run.id, "state": "preparing", **{k: job[k] for k in ("into", "into_head", "branch_head")},
               "command_id": command_id(job["command"]), "started": time.time(), "owner": os.getpid(), "owner_start": process_start(os.getpid()) or ""}
        try:
            self._spawn(target=lambda: self._act(key, run), daemon=True).start()
        except Exception as e:  # noqa: BLE001 - no thread: release the project, say why
            self._release(key, run)
            run.done.set()
            return {**rec, "state": "not-run", "reason": "internal", "detail": str(e)[:200], "ended": time.time()}
        return rec

    def cancel(self, fid: str) -> None:
        """Ask the request's test to stop. Returns at once: its thread ends the processes and removes the worktree."""
        with self._lock:
            run = self._last.get(fid)
        if run:
            run.stop.set()

    def wait(self, fid: str, timeout: float) -> bool:
        with self._lock:
            run = self._last.get(fid)
        return run.done.wait(timeout) if run else True

    # ---- the thread ----
    def _release(self, key: str, run: _Run) -> None:
        with self._lock:
            if self._busy.get(key) is run:
                del self._busy[key]

    def _tell(self, run: _Run, patch: dict) -> bool:
        return bool(self._on_update(run.job["fid"], run.id, patch))

    def _act(self, key: str, run: _Run) -> None:
        patch = None
        try:
            patch = self._test(run)
        except Exception as e:  # noqa: BLE001 - never leave the project busy, nor the card testing, for ever
            traceback.print_exc(file=sys.stderr)
            patch = {"state": "not-run", "reason": "internal", "detail": type(e).__name__}
        try:
            if run.pid:
                _kill_group(run.pid, self._kill_after_s)          # what the suite left running, or all of it when it was stopped
            self._clean(run)
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
        self._release(key, run)                                   # before the result is known: «test again» can start at once
        try:
            if patch:
                self._tell(run, {**patch, "ended": time.time(), **{k: None for k in PRIVATE}})
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
        finally:
            run.done.set()
            with self._lock:
                if self._last.get(run.job["fid"]) is run:
                    del self._last[run.job["fid"]]

    def _clean(self, run: _Run) -> None:
        """Remove this run's worktree, and those an earlier run could not remove."""
        repo, d = run.job["path"], Path(run.job["dir"])
        for p in d.glob(FOLDER + "*"):
            if p.is_dir() and _is_junction(p):
                combine.remove(repo, str(p))

    def _folder(self, run: _Run) -> Path:
        d = Path(run.job["dir"])
        d.mkdir(parents=True, exist_ok=True)
        dest = d / FOLDER
        if dest.exists():
            combine.remove(run.job["path"], str(dest))
        return d / f"{FOLDER}-{run.id}" if dest.exists() else dest          # held by a process we may not touch: use another

    def _test(self, run: _Run) -> "dict | None":
        """The final patch, or None when nobody is waiting for it (cancelled)."""
        job = run.job
        dest = self._folder(run)
        if not self._tell(run, {"worktree": str(dest)}):
            return None
        try:
            res = self._combine(job["path"], [job["branch_head"]], str(dest))
        except combine.CombineError as e:
            return {"state": "not-run", "reason": "worktree", "detail": redact(str(e))[:300]}
        files = next(iter(res["conflicts"].values()), [])
        if files:
            return {"state": "conflict", "files": files[:20]}
        if res["conflicts"] or res["missing"]:
            return {"state": "not-run", "reason": "worktree", "detail": "git merge failed"}
        parents = _git(dest, "rev-parse", f"{res['head']}^1", f"{res['head']}^2")[1].split()
        if parents != [job["into_head"], job["branch_head"]]:
            return {"state": "not-run", "reason": "parents"}
        if run.stop.is_set():
            return None
        return self._suite(run, dest)

    def _suite(self, run: _Run, dest: Path) -> "dict | None":
        job, log = run.job, Path(run.job["dir"]) / "junction.log"
        argv = [sys.executable, str(Path(testslot.__file__).resolve()), "--home", str(self.home), "run", "--", *job["command"]]
        own = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)} \
            if os.name == "nt" else {"start_new_session": True}
        with open(log, "wb") as out:
            try:
                proc = subprocess.Popen(argv, cwd=str(dest), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=clean_env(), **own)
            except OSError as e:
                return {"state": "not-run", "reason": "start", "detail": str(e)[:300]}
        run.pid = proc.pid
        known = self._tell(run, {"state": "waiting", "pid": proc.pid, "pid_start": process_start(proc.pid) or "", "log": str(log)})
        stopped = self._watch(run, proc, dest) if known else {}
        if stopped is not None:
            _kill_group(proc.pid, self._kill_after_s)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
            return stopped or None
        return self._result(proc.returncode, log)

    def _watch(self, run: _Run, proc, dest: Path) -> "dict | None":
        """Wait for the suite. None: it ended by itself; {}: nobody wants it any more; else the reason it has to be stopped."""
        job = run.job
        began = None                            # when it got its slot, on this process's own clock
        next_heads = next_slot = time.monotonic()
        doubt = False                           # the last reading had an empty field: git failed, or the branch is really gone
        while proc.poll() is None:
            if run.stop.wait(STEP_S):
                return {}
            now = time.monotonic()
            if began is None and now >= next_slot:
                since = self._slot_since(proc.pid, dest)
                next_slot = now + self._slot_poll_s
                if since:
                    began = now - max(0.0, time.time() - since)
                    if not self._tell(run, {"state": "running", "since": since}):
                        return {}
            if began is not None and now - began > job["timeout"]:
                return {"state": "not-run", "reason": "timeout"}
            if now >= next_heads:
                next_heads = now + self._poll_s
                current = heads(job["path"], job["branch"])
                if current["into_head"] and not _same_heads(job, current):      # no HEAD at all: git failed, asked again shortly
                    if doubt or all(current.values()):
                        return {"state": "stale", "reason": "moved"}
                    doubt = True
                else:
                    doubt = False
        return None

    def _slot_since(self, pid: int, dest: Path) -> "float | None":
        """When this test got its slot; None while it waits. The folder counts too: with a virtual environment on Windows the
        process that holds the slot is a child of the one started here."""
        try:
            rows = self._status(self.home)
        except Exception:  # noqa: BLE001 - only information: asked again shortly
            traceback.print_exc(file=sys.stderr)
            return None
        for r in rows:
            if r.get("busy") and r.get("since") and (r.get("pid") == pid or (r.get("cwd") and self._key(r["cwd"]) == self._key(dest))):
                return float(r["since"])
        return None

    @staticmethod
    def _result(code: int, log: Path) -> dict:
        if code == 127:
            with open(log, encoding="utf-8", errors="replace") as fh:
                why = next((ln for _, ln in zip(range(LOG_HEAD), fh) if ln.startswith(NOT_STARTED)), "")
            if why:
                return {"state": "not-run", "reason": "start", "code": code, "detail": redact(why[len(NOT_STARTED):].strip())[:300]}
        if code < 0:
            return {"state": "not-run", "reason": "killed", "code": code}
        out = {"state": "passed" if code == 0 else "failed", "code": code, **testnumbers.read(log)}
        return {**out, "reason": "signal"} if code > 128 and os.name != "nt" else out
