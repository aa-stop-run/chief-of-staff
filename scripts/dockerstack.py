"""«Docker services» on a project page: the state of a project's Docker Compose stack, and «Start» / «Stop».

Only two commands are ever run, by the server and never by a worker, in the project's own folder: `docker compose up -d`
and `docker compose stop` (containers stop, nothing is removed: no `down`, no volumes, no images). An action runs in the
background, one at a time per project; the page polls the state. Output kept for the page is short and redacted."""
from __future__ import annotations

import json
import os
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


class Stacks:
    def __init__(self, run=subprocess.run, docker=docker_bin, clock=time.monotonic, spawn=threading.Thread):
        self._run, self._docker, self._clock, self._spawn = run, docker, clock, spawn
        self._lock = threading.Lock()
        self._busy: dict = {}       # path -> action running now
        self._last: dict = {}       # path -> {action, ok, output, at}
        self._cache: dict = {}      # path -> (time, status without busy/last)
        self._done: dict = {}       # path -> Event, set when the running action ends

    # ---- reading
    def status(self, path: str) -> dict | None:
        name = compose_file(path)
        if name is None:
            return None
        key = str(Path(path))
        with self._lock:
            hit = self._cache.get(key)
            busy, last = self._busy.get(key), self._last.get(key)
        if hit and self._clock() - hit[0] < CACHE_S:
            base = hit[1]
        else:
            base = {"file": name, **self._read(path)}
            with self._lock:
                self._cache[key] = (self._clock(), base)
        return {**base, "busy": busy, "last": last}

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
        if cfg.returncode != 0 or ps.returncode != 0:
            return {**empty, "error": f"Docker did not answer: {_last_line(ps.stderr or cfg.stderr)}"}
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
        key = str(Path(path))
        with self._lock:
            if key in self._busy:
                raise ValueError(f"the Docker services are already being changed ({self._busy[key]})")
            self._busy[key] = action
            self._done[key] = threading.Event()
        self._spawn(target=lambda: self._act(path, key, action), daemon=True).start()
        return self.status(path)

    def _act(self, path: str, key: str, action: str) -> None:
        try:
            r = self._compose(path, ACTIONS[action], TIMEOUTS[action])
            result = {"ok": r.returncode == 0, "output": _tail((r.stdout or "") + "\n" + (r.stderr or ""))}
        except subprocess.TimeoutExpired:
            result = {"ok": False, "output": f"docker compose {action} took too long and was left running in Docker"}
        except (OSError, subprocess.SubprocessError) as e:
            result = {"ok": False, "output": f"could not run docker: {_last_line(str(e))}"}
        with self._lock:
            self._last[key] = {"action": action, **result, "at": time.time()}
            self._busy.pop(key, None)
            self._cache.pop(key, None)
            done = self._done.pop(key, None)
        if done:
            done.set()

    def wait(self, path: str, timeout: float) -> None:
        """Tests: wait for the running action of `path` to end."""
        with self._lock:
            done = self._done.get(str(Path(path)))
        if done:
            done.wait(timeout)
