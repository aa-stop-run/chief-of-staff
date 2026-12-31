"""«Docker services» on a project page: the state of a project's Docker Compose stack, and «Start» / «Stop».

Only two commands are ever run, by the server and never by a worker, in the project's own folder: `docker compose up -d`
and `docker compose stop` (containers stop, nothing is removed: no `down`, no volumes, no images). An action runs in the
background, one at a time per project; the page polls the state. Output kept for the page is short and redacted."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from projectview import redact

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
ACTIONS = {"up": ["up", "-d"], "stop": ["stop"]}
TIMEOUTS = {"up": 1800, "stop": 300}          # `up` may build images the first time
STATUS_TIMEOUT = 20
CACHE_S = 10
MAX_OUTPUT = 1500
UNREADABLE = "docker compose could not read the project (exit code {0}): run «docker compose config --quiet» in its folder to see why"
_WINDOWS_DOCKER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "resources" / "bin" / "docker.exe"


def compose_file(path: str) -> str | None:
    """The compose file docker would use in `path`, or None."""
    return next((n for n in COMPOSE_FILES if (Path(path) / n).is_file()), None)


def docker_bin() -> str | None:
    found = shutil.which("docker")
    if found:
        return found
    return str(_WINDOWS_DOCKER) if os.name == "nt" and _WINDOWS_DOCKER.is_file() else None   # Docker Desktop, not on PATH


def _tail(text: str) -> str:
    text = redact((text or "").strip())
    return text if len(text) <= MAX_OUTPUT else "…" + text[-(MAX_OUTPUT - 1):]


def _last_line(text: str) -> str:
    lines = [x for x in (text or "").strip().splitlines() if x.strip()]
    return redact(lines[-1].strip())[:300] if lines else "no detail"


def unreadable(path, run, docker: str) -> str:
    """Why the compose file of `path` cannot be read, or "" when it can. An error of Compose about a file it cannot read may quote
    values of the environment (a port, say), so its output is never read, only the exit code."""
    try:
        r = run([docker, "compose", "config", "--quiet"], cwd=str(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT, timeout=STATUS_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "Docker did not answer in time"
    except (OSError, subprocess.SubprocessError) as e:
        return f"could not run docker: {type(e).__name__}"
    return "" if r.returncode == 0 else UNREADABLE.format(r.returncode)


def _ps_rows(out: str) -> list:
    """`docker compose ps --format json`: one object per line in recent versions, a JSON array in older ones."""
    out = (out or "").strip()
    if not out:
        return []
    if out.startswith("["):
        rows = json.loads(out)
    else:
        rows = [json.loads(line) for line in out.splitlines() if line.strip()]
    return [r for r in rows if isinstance(r, dict)]


def _label(labels: str, key: str) -> str:
    """One label out of `docker ps`'s comma-joined «k=v,k=v» (a value may contain commas: it ends at the next «,key=»)."""
    m = re.search(rf"(?:^|,){re.escape(key)}=(.*?)(?=,[\w.-]+=|$)", labels or "")
    return m.group(1) if m else ""


def foreign_containers(path: str, run=subprocess.run, docker=docker_bin) -> list:
    """Containers that this folder's compose file would collide with but that were started from ANOTHER folder (a copy of
    the project deployed by hand): the same fixed `container_name`, or the same compose project name. [{name, folder,
    state}]; [] when Docker cannot tell. The compose file is read without interpolation, so a variable missing from this
    folder's .env does not hide the check."""
    d = docker()
    if not d or compose_file(path) is None:
        return []
    kw = {"cwd": str(path), "capture_output": True, "text": True, "timeout": STATUS_TIMEOUT, "encoding": "utf-8", "errors": "replace"}
    try:
        cfg = run([d, "compose", "config", "--no-interpolate", "--format", "json"], **kw)
        if cfg.returncode != 0:
            return []
        conf = json.loads(cfg.stdout or "{}")
        if not isinstance(conf, dict):
            return []
        ps = run([d, "ps", "-a", "--format", "{{json .}}"], **kw)
        rows = _ps_rows(ps.stdout) if ps.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    project = str(conf.get("name") or "")
    names = {s.get("container_name") for s in (conf.get("services") or {}).values() if isinstance(s, dict) and s.get("container_name")}
    here = os.path.normcase(os.path.abspath(str(path)))
    out = []
    for r in rows:
        labels, name = str(r.get("Labels") or ""), str(r.get("Names") or "")
        if name not in names and not (project and _label(labels, "com.docker.compose.project") == project):
            continue
        folder = _label(labels, "com.docker.compose.project.working_dir")
        if folder and os.path.normcase(os.path.abspath(folder)) == here:
            continue
        out.append({"name": name, "folder": folder, "state": str(r.get("State") or "")})
    return out


class Stacks:
    def __init__(self, run=subprocess.run, docker=docker_bin, clock=time.monotonic, spawn=threading.Thread):
        self._run, self._docker, self._clock, self._spawn = run, docker, clock, spawn
        self._lock = threading.Lock()
        self._busy: dict = {}       # path -> action running now
        self._last: dict = {}       # path -> {action, ok, output, at}
        self._cache: dict = {}      # path -> (time, status without busy/last)
        self._done: dict = {}       # path -> Event, set when the running action ends
        self._reading: set = set()  # paths docker is being asked about now: one read at a time (a hung docker is asked once)
        self._gen: dict = {}        # path -> generation, bumped when an action ends: an older read never overwrites the newer state
        self.blocked = lambda key: None   # set by the server: why the project cannot be changed now («Install» running), or None

    def busy(self, path) -> str | None:
        with self._lock:
            return self._busy.get(str(Path(path)))

    def invalidate(self, path) -> None:
        """Something else changed the containers (an install): read docker again on the next poll."""
        key = str(Path(path))
        with self._lock:
            self._cache.pop(key, None)
            self._gen[key] = self._gen.get(key, 0) + 1

    # ---- reading
    def status(self, path: str) -> dict | None:
        name = compose_file(path)
        if name is None:
            return None
        key = str(Path(path))
        with self._lock:
            hit = self._cache.get(key)
            stale = not hit or self._clock() - hit[0] >= CACHE_S
            mine = stale and key not in self._reading
            if mine:
                self._reading.add(key)
                gen = self._gen.get(key, 0)
        if mine:
            base = {"file": name, "available": False, "services": [], "running": 0, "total": 0, "error": "could not run docker: unexpected error",
                    "elsewhere": []}
            try:
                base = {"file": name, **self._read(path), "elsewhere": self._elsewhere(path)}
            finally:
                with self._lock:
                    self._reading.discard(key)
                    if self._gen.get(key, 0) == gen:
                        self._cache[key] = (self._clock(), base)
        else:                       # fresh, or another request is asking docker: the last known state (or «checking»)
            base = hit[1] if hit else {"file": name, "available": False, "services": [], "running": 0, "total": 0, "error": "", "checking": True,
                                       "elsewhere": []}
        with self._lock:
            busy, last = self._busy.get(key), self._last.get(key)
        return {**base, "busy": busy, "last": last}

    def _elsewhere(self, path: str) -> list:
        """This project's containers that were started from another folder (a copy deployed by hand)."""
        return foreign_containers(path, run=self._run, docker=self._docker) if self._docker() else []

    def _compose(self, path: str, args: list, timeout: int):
        return self._run([self._docker() or "docker", "compose", *args], cwd=str(path), capture_output=True, text=True,
                         timeout=timeout, encoding="utf-8", errors="replace")

    def _read(self, path: str) -> dict:
        empty = {"available": False, "services": [], "running": 0, "total": 0}
        if not self._docker():
            return {**empty, "error": "Docker is not installed on this machine"}
        try:
            cfg = self._compose(path, ["config", "--services"], STATUS_TIMEOUT)
            ps = self._compose(path, ["ps", "-a", "--format", "json"], STATUS_TIMEOUT) if cfg.returncode == 0 else cfg
        except (OSError, subprocess.SubprocessError) as e:
            return {**empty, "error": f"could not run docker: {_last_line(str(e))}"}
        if cfg.returncode != 0:                       # never its stderr: it may quote values of the environment
            return {**empty, "error": UNREADABLE.format(cfg.returncode)}
        if ps.returncode != 0:
            return {**empty, "error": f"Docker did not answer: {_last_line(ps.stderr)}"}
        try:
            rows = {r.get("Service"): r for r in _ps_rows(ps.stdout)}
        except ValueError:
            return {**empty, "error": "Docker gave an answer the Chief cannot read"}
        services = []
        for s in sorted(x.strip() for x in cfg.stdout.splitlines() if x.strip()):
            r = rows.get(s)
            services.append({"name": s, "state": str(r.get("State", "")) if r else "not created", "status": str(r.get("Status", "")) if r else ""})
        running = sum(1 for s in services if s["state"] == "running")
        return {"available": True, "services": services, "running": running, "total": len(services), "error": ""}

    # ---- acting
    def start(self, path: str, action) -> dict:
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError("unknown action: use up or stop")
        if compose_file(path) is None:
            raise ValueError("this project has no Docker Compose file")
        if not self._docker():
            raise ValueError("Docker is not installed on this machine")
        other = self._elsewhere(path)
        if other:                          # Start here would collide with them, Stop here would not reach them
            raise ValueError(f"this project's services run from another folder ({other[0]['folder'] or other[0]['name']}): "
                             "start and stop them there")
        key = str(Path(path))
        with self._lock:
            if key in self._busy:
                raise ValueError(f"the Docker services are already being changed ({self._busy[key]})")
            self._busy[key] = action
            self._done[key] = threading.Event()
        if self.blocked(key):              # asked after marking: an install does the same, so both can never pass at once
            with self._lock:
                self._busy.pop(key, None)
                done = self._done.pop(key, None)
            if done:
                done.set()
            raise ValueError("the project is being installed: wait for it to end")
        try:
            self._spawn(target=lambda: self._act(path, key, action), daemon=True).start()
        except Exception as e:  # noqa: BLE001  (no thread: release the project, say why)
            self._finish(key, action, {"ok": False, "output": f"could not start: {e}"})
            raise ValueError(f"could not start docker compose {action}: {e}") from e
        return self.status(path)

    def _act(self, path: str, key: str, action: str) -> None:
        result = {"ok": False, "output": "could not run docker: unexpected error"}
        try:
            r = self._compose(path, ACTIONS[action], TIMEOUTS[action])
            why = unreadable(path, self._run, self._docker() or "docker") if r.returncode != 0 else ""
            result = {"ok": r.returncode == 0, "output": why or _tail((r.stdout or "") + "\n" + (r.stderr or ""))}
        except subprocess.TimeoutExpired:
            result = {"ok": False, "output": f"docker compose {action} took too long and was left running in Docker"}
        except (OSError, subprocess.SubprocessError) as e:
            result = {"ok": False, "output": f"could not run docker: {_last_line(str(e))}"}
        except Exception as e:  # noqa: BLE001  (never leave the project «busy» for ever)
            result = {"ok": False, "output": f"could not run docker: {type(e).__name__}"}
        finally:
            self._finish(key, action, result)

    def _finish(self, key: str, action: str, result: dict) -> None:
        with self._lock:
            self._last[key] = {"action": action, **result, "at": time.time()}
            self._busy.pop(key, None)
            self._cache.pop(key, None)
            self._gen[key] = self._gen.get(key, 0) + 1
            done = self._done.pop(key, None)
        if done:
            done.set()

    def wait(self, path: str, timeout: float) -> None:
        """Tests: wait for the running action of `path` to end."""
        with self._lock:
            done = self._done.get(str(Path(path)))
        if done:
            done.wait(timeout)
