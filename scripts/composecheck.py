"""The default verification of a compose install without a `verify` of its own: every service of the compose file stays up.

Run as a script in the project's folder, by the same `installverify` that runs a `verify` command (several attempts, twice in a row);
exit code 0 passes, 1 fails, and one line per service says why. Read-only: `docker compose config` and `ps`, `docker info` and
`docker inspect`, never a shell. It proves that the containers stay up, not that the application answers.

Only fixed sentences, service names, counts, states and exit codes are ever printed: the compose configuration holds the services'
environment and Compose's errors can quote it."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime

import dockerstack
from dockerstack import UNREADABLE

MIN_UP_S = 15                   # seconds a container must have been running: a restart loop never gets there
BUDGET_S = 8                    # all the calls of one attempt; less than installverify.ATTEMPT_S, so the explanation gets out
NO_ANSWER = "Docker did not answer in time"
NO_LIST = "Docker could not list the containers (exit code {0})"
NO_DOCKER = "Docker is not installed on this machine"
CANNOT_READ = "Docker gave an answer the Chief cannot read"
TASK_HINT = ("if a service is meant to finish, make the one that needs it depend on it with "
             "«service_completed_successfully», or write a «verify» in projects.json")
SLOW_HINT = "if a service needs longer to start, write a «verify» with a larger «timeout» (up to 900 s) in projects.json"
_PASSED = re.compile(r"«(.+)» (?:\d+/\d+ running(?:, healthy)?|finished with exit code 0, as another service expects)")


def _expected(service: dict) -> int:
    scale = service.get("scale")
    if scale is None:                                   # 0 is a value, not «missing»
        scale = (service.get("deploy") or {}).get("replicas")
    return 1 if scale is None else int(scale)


def _awaited(services: dict, name: str) -> bool:
    """Does another service wait for this one to finish well?"""
    return any((((s or {}).get("depends_on") or {}).get(name) or {}).get("condition") == "service_completed_successfully"
               for other, s in services.items() if other != name)


def _service(name: str, expected: int, rows: list, up: dict, awaited: bool) -> tuple[bool, str, str]:
    """(passes, the line, the hint its failure calls for) of one service."""
    done = [r for r in rows if r.get("State") == "exited" and r.get("ExitCode") == 0]
    if awaited and len(done) == len(rows) >= expected:
        return True, f"«{name}» finished with exit code 0, as another service expects", ""
    good = [r for r in rows if r.get("State") == "running" and (r.get("Health") or "") in ("", "healthy")
            and up.get(r.get("ID"), 0) >= MIN_UP_S]
    count = f"«{name}» {len(good)}/{expected}"
    if len(good) == len(rows) >= expected:
        healthy = all(r.get("Health") == "healthy" for r in rows)
        return True, f"{count} running{', healthy' if healthy else ''}", ""
    exited = sorted((r.get("ExitCode") or 0 for r in rows if r.get("State") == "exited"), key=lambda c: c == 0)
    other = [str(r.get("State")) for r in rows if r.get("State") not in ("running", "exited")]
    if exited:
        return False, f"{count} up; exited with code {exited[0]}", TASK_HINT if exited[0] == 0 else ""
    if any(r.get("Health") == "unhealthy" for r in rows):
        return False, f"{count} up; unhealthy", ""
    if other:
        return False, f"{count} up; state {other[0]}", ""
    if len(rows) < expected:
        return False, f"{count} up; a container is missing", ""
    if any(r.get("Health") == "starting" for r in rows):
        return False, f"{count} up; its health check is still starting", SLOW_HINT
    return False, f"{count} up; running for less than {MIN_UP_S} s", ""


def judge(config: dict, rows: list, up: dict) -> tuple[bool, list]:
    """(passes, lines). `config`: `docker compose config --format json`; `rows`: the lines of `ps`; `up`: seconds each container
    (full id) has been running. The order of the lines keeps the failures in sight when the output is cut from the start."""
    services = config.get("services") or {}
    skipped, passed, failed, hints = [], [], [], set()
    for name in sorted(services):
        service = services[name] or {}
        if "provider" in service:
            skipped.append(f"«{name}» not verified: it is run by a provider and has no container")
            continue
        expected = _expected(service)
        if expected <= 0:
            continue
        mine = [r for r in rows if r.get("Service") == name
                and dockerstack._label(str(r.get("Labels") or ""), "com.docker.compose.oneoff") != "True"]
        ok, line, hint = _service(name, expected, mine, up, _awaited(services, name))
        (passed if ok else failed).append(line)
        hints.add(hint)
    if not passed and not failed:
        return False, skipped + ["there is no service to verify"]
    return not failed, skipped + passed + failed + [h for h in (TASK_HINT, SLOW_HINT) if h in hints]


def names(text: str) -> list:
    """The services that passed, read back from the lines of a result."""
    return [m.group(1) for m in map(_PASSED.fullmatch, (text or "").splitlines()) if m]


def _when(text: str) -> datetime:
    """Docker's dates: nanoseconds, with «Z» or an offset (Python 3.10 takes neither)."""
    text = re.sub(r"(\.\d{6})\d+", r"\1", text.strip().replace("Z", "+00:00"))
    return datetime.fromisoformat(text)


class _Failed(Exception):
    """Why the attempt cannot tell: the message is the line to print."""


def check(cwd, run=subprocess.run, docker=dockerstack.docker_bin, clock=time.monotonic) -> tuple[bool, list]:
    """One attempt: ask Docker about the compose project in `cwd` and judge it."""
    binary = docker()
    if not binary:
        return False, [NO_DOCKER]
    end = clock() + BUDGET_S

    def call(*args):
        left = end - clock()
        if left <= 0:
            raise _Failed(NO_ANSWER)
        try:
            return run([binary, *args], cwd=str(cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=left,
                       encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise _Failed(NO_ANSWER) from None
        except (OSError, subprocess.SubprocessError):
            raise _Failed(NO_DOCKER) from None

    def answer(args, sentence):
        r = call(*args)
        if r.returncode != 0:                           # never its stderr: Compose quotes values of the environment
            raise _Failed(sentence.format(r.returncode))
        return r.stdout or ""

    try:
        config = json.loads(answer(["compose", "config", "--format", "json"], UNREADABLE))
        now = _when(answer(["info", "--format", "{{.SystemTime}}"], NO_LIST))     # before `inspect`: in doubt, count less time
        rows = dockerstack._ps_rows(answer(["compose", "ps", "-a", "--no-trunc", "--format", "json"], NO_LIST))
        services = config.get("services") or {}
        ids = [r["ID"] for r in rows if r.get("Service") in services and r.get("ID")]
        up = {}
        if ids:                                         # its exit code is not looked at: one container may have just gone
            for line in (call("inspect", "--format", "{{.Id}} {{.State.StartedAt}}", *ids).stdout or "").splitlines():
                cid, _, started = line.partition(" ")
                up[cid] = (now - _when(started)).total_seconds()
        return judge(config, rows, up)
    except _Failed as e:
        return False, [str(e)]
    except (ValueError, TypeError, AttributeError, KeyError):
        return False, [CANNOT_READ]


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")        # «» on a Windows console
    ok, lines = check(".")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
