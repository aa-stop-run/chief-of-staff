"""Claude Code's background service, for stopping a session whose process already ended.

Claude Code ends the process of a session left waiting for about an hour (a reboot ends them all), but keeps the session listed as open,
and its service leaves 5 seconds after the last process. `claude stop` is a request to that service: without it the command fails and the
session stays listed as `blocked` for ever. With the service up, the same command marks the session stopped (checked with 2.1.358)."""
import subprocess
import sys
import time
from contextlib import contextmanager

TRIES, WAIT_S = 10, 1.0           # the service answers after 1 to 3 seconds
CLOSE = ["claude", "daemon", "stop", "--any", "--keep-workers"]      # a worker started meanwhile goes on; the next command brings the service back


@contextmanager
def _service(env, run, flags):
    """The service, running for as long as this lasts. One that already runs makes ours exit at once, and is left as it was."""
    proc = subprocess.Popen(["claude", "daemon", "run"], env=env, creationflags=flags, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            try:
                run(CLOSE)
                proc.wait(timeout=10)
            except (OSError, subprocess.SubprocessError) as e:       # never killed: a worker may be running in it
                print(f"[workers] Claude Code's background service was left running: {e}", file=sys.stderr)


def stop_with_service(stop, run, env=None, flags: int = 0) -> "str | None":
    """Repeat `stop()` (None when it worked, else the reason) with the service up. Returns what the last try said."""
    problem = None
    with _service(env, run, flags) as proc:
        for _ in range(TRIES):
            time.sleep(WAIT_S)
            ours = proc.poll() is None
            problem = stop()
            if problem is None or not ours:
                break
    return problem
