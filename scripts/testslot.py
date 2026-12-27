"""Test slots: the heavy test runs of the workers (full suites, Docker builds and test containers, whole-project type-checks)
share the machine, so each one waits for a free slot and for enough free memory before it starts.

    python scripts/testslot.py [--home DIR] run -- <command> [args...]     wait, run, return the command's exit code
    python scripts/testslot.py [--home DIR] status                         which slots are busy and by what
    python scripts/testslot.py [--home DIR] guard                          Claude Code hook (PreToolUse, Bash): refuses a heavy
                                                                           test command that does not go through `run`

Settings (`test_slots` in projects.json): `slots` (default 2, 1-16) and `min_free_mb` (default 3072; 0 = do not look at memory).
A slot is a lock on a file in `<home>/state/testslots/`: the operating system releases it when the process ends, however it
ends, so a slot is never left taken. On Linux the command is also stopped when this process dies."""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home as homemod  # noqa: E402

DEFAULT_SLOTS, DEFAULT_MIN_FREE_MB, POLL_S, REPORT_EVERY_S = 2, 3072, 5, 60


def settings(cfg: dict) -> dict:
    raw = cfg.get("test_slots") if isinstance(cfg.get("test_slots"), dict) else {}

    def num(key, default, lo, hi):
        v = raw.get(key, default)
        return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default
    return {"slots": num("slots", DEFAULT_SLOTS, 1, 16), "min_free_mb": num("min_free_mb", DEFAULT_MIN_FREE_MB, 0, 1_000_000)}


def free_mb() -> "int | None":
    """Memory the system can still give (MemAvailable on Linux, available physical memory on Windows); None if unknown."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    if sys.platform == "win32":
        import ctypes

        class MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MemStatus()
        st.dwLength = ctypes.sizeof(MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return int(st.ullAvailPhys // (1024 * 1024))
    return None


class Slot:
    """An exclusive, non-blocking lock on one slot file; `None` from `take` when another process holds it."""

    def __init__(self, fh, path: Path):
        self.fh, self.path = fh, path

    @classmethod
    def take(cls, path: Path) -> "Slot | None":
        fh = open(path, "a+", encoding="utf-8")
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None
        return cls(fh, path)

    def note(self, info: dict) -> None:
        """Who holds the slot (read by `status`); written next to the lock, never inside the locked byte on Windows."""
        try:
            self.path.with_suffix(".json").write_text(json.dumps(info), encoding="utf-8")
        except OSError:
            pass

    def release(self) -> None:
        try:
            self.path.with_suffix(".json").unlink(missing_ok=True)
        except OSError:
            pass
        try:
            if sys.platform == "win32":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.fh.close()


def slot_dir(home: Path) -> Path:
    d = homemod.state_dir(home) / "testslots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def take_any(d: Path, n: int) -> "Slot | None":
    for i in range(n):
        s = Slot.take(d / f"slot-{i}.lock")
        if s:
            return s
    return None


def wait_for_slot(home: Path, out=sys.stderr, sleep=time.sleep, free=free_mb, clock=time.monotonic) -> Slot:
    """Block until a slot is free and the memory allows a run; say why it waits (at once, then once a minute)."""
    cfg = settings(homemod.read_config(home))
    d, start, said = slot_dir(home), clock(), None
    while True:
        slot = take_any(d, cfg["slots"])
        if slot:
            mb = free() if cfg["min_free_mb"] else None
            if mb is None or mb >= cfg["min_free_mb"]:
                if said is not None:
                    print(f"[testslot] free after {int(clock() - start)} s: running", file=out, flush=True)
                return slot
            slot.release()
            reason = f"only {mb} MB of memory free (at least {cfg['min_free_mb']} MB needed)"
        else:
            reason = f"all {cfg['slots']} test slots are in use by other workers"
        if said is None or clock() - said >= REPORT_EVERY_S:
            print(f"[testslot] waiting: {reason}", file=out, flush=True)
            said = clock()
        sleep(POLL_S)


def _die_with_parent() -> None:
    """Linux: the command gets SIGTERM if this process dies (so a killed worker does not leave a suite running unslotted)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def run(home: Path, cmd: list, out=sys.stderr, **wait_kw) -> int:
    if not cmd:
        print("[testslot] nothing to run: give the command after --", file=out)
        return 2
    slot = wait_for_slot(home, out=out, **wait_kw)
    try:
        slot.note({"pid": os.getpid(), "cwd": os.getcwd(), "command": " ".join(cmd)[:300], "since": time.time()})
        try:
            proc = subprocess.Popen(cmd, preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None)
        except OSError as e:
            named = "" if cmd[0] in str(e) else f"{cmd[0]}: "        # Windows does not say which program it did not find
            print(f"[testslot] could not start the command: {named}{e}", file=out)
            return 127

        def forward(signum, _frame):
            proc.send_signal(signum)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, forward)
            except (ValueError, OSError):
                pass
        return proc.wait()
    finally:
        slot.release()


def status(home: Path) -> list:
    """One row per configured slot: free, or the holder's command and since when (only what the holder wrote)."""
    cfg = settings(homemod.read_config(home))
    d, rows = slot_dir(home), []
    for i in range(cfg["slots"]):
        lock = d / f"slot-{i}.lock"
        s = Slot.take(lock)
        if s:
            s.release()
            rows.append({"slot": i, "busy": False})
            continue
        try:
            info = json.loads(lock.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        rows.append({"slot": i, "busy": True, **{k: info.get(k) for k in ("pid", "cwd", "command", "since")}})
    return rows


# ---- the guard: a Claude Code PreToolUse hook on Bash that refuses a heavy test command not run through a slot ----
HEAVY = (
    ("pytest", re.compile(r"(?:^|[\s;&|(])(?:python3?\s+-m\s+)?pytest(?![\w.-])(?P<rest>[^;&|]*)")),
    ("docker", re.compile(r"\bdocker(?:-compose|\s+compose)\b(?!\s+(?:ps|logs|ls|config|images|version|top|stop|down|rm)\b)")),
    ("docker", re.compile(r"\bdocker\s+(?:run|build|buildx)\b")),
    ("js", re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:test|build|typecheck)\b")),
    ("js", re.compile(r"\b(?:tsc|vitest|jest)(?![\w.-])")),
    ("make", re.compile(r"\bmake\s+(?:test|check)\b|\b(?:tox|nox)\b")),
    ("script", re.compile(r"\b(?:ba)?sh\s+\S*(?:suite|tests?|run_?tests?|full|regression)\S*\.sh\b")),
)


def heavy(command: str) -> str:
    """The kind of heavy test run `command` starts outside a slot ('' when none): a full pytest run (one named test file or
    test id is fine), Docker builds/runs/compose, JS test/build/type-check, make test, or a suite script."""
    c = command or ""
    if "testslot.py" in c or re.search(r"(?:^|\s)--(?:version|help)\b", c):
        return ""
    for kind, rx in HEAVY:
        for m in rx.finditer(c):
            if kind == "pytest" and re.search(r"\S+\.py\b|::", m.group("rest") or ""):
                continue                     # one test file or one test: quick enough
            return kind
    return ""


def guard(stdin_text: str, wrapper: str) -> str:
    """The hook's answer: a JSON refusal naming the wrapper, or '' to let Claude Code decide as usual. Never fails closed."""
    try:
        data = json.loads(stdin_text or "{}")
        command = (data.get("tool_input") or {}).get("command") or ""
    except (ValueError, AttributeError):
        return ""
    if not isinstance(command, str) or not heavy(command):
        return ""
    reason = ("Heavy test runs share this machine with other workers: run this through the test slot, which waits for a free "
              f"slot and enough memory, e.g. {wrapper} run -- bash -c '<the same command>'. Run it in the foreground or wait for "
              "it; do not start several suites at once.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run a heavy test command when a test slot and enough memory are free.")
    ap.add_argument("--home", help="the Chief's data folder (default: the usual one)")
    sub = ap.add_subparsers(dest="action", required=True)
    r = sub.add_parser("run", help="wait for a slot, run the command, return its exit code")
    r.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("status", help="show the slots")
    sub.add_parser("guard", help="Claude Code PreToolUse hook: refuse a heavy test command not run through a slot")
    a = ap.parse_args(argv)
    home = Path(a.home) if a.home else homemod.default_home()
    if a.action == "guard":
        me = Path(__file__).resolve().as_posix()
        out = guard(sys.stdin.read(), f'"{Path(sys.executable).as_posix()}" "{me}" --home "{home.as_posix()}"')
        if out:
            print(out)
        return 0
    if a.action == "status":
        for row in status(home):
            print(json.dumps(row, ensure_ascii=False))
        return 0
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    return run(home, cmd)


if __name__ == "__main__":
    sys.exit(main())
