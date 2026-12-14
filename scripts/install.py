"""«Install on this server»: bring a project's checkout up to date with its upstream and install it, on the machine where
this Chief runs. Run by the server, never by a worker, in two steps like «Integrate»:

- `plan` fetches the upstream and reads: the commits that would come in, the exact commands and why it cannot run. It returns
  `expect`, the state the plan describes. Fetching only updates the remote-tracking refs; the checkout is not touched.
- `Installer.start` is called only after the user's confirmation. It plans again and refuses if anything changed, so the click
  authorises exactly the commands that were on screen; then, in the background, one install at a time per project:
  `git merge --ff-only <the upstream commit shown>` (never a real merge, never a reset) and the install step.

The install step is, in this order: the project's own command from projects.json (`install`: {"<project>": {"command":
"systemctl --user restart app.service", "timeout": 600}}), run without a shell; else `docker compose up -d --build` when the
folder has a compose file; else nothing (only the code is updated). The command is only ever read from projects.json, which
the dashboard never writes it to, so the page cannot make the server run a command of its choosing."""
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import dockerstack
from integrate import CRED_RE, _git, _last_line

FETCH_TIMEOUT = 90
BUILD_TIMEOUT = 3600            # `up -d --build` builds every image of the project
COMMAND_TIMEOUT = 900
MAX_TIMEOUT = 3600
MAX_COMMITS = 30
BUILD = ["up", "-d", "--build"]
_INVALID = "the install entry of this project in projects.json is invalid: {0}"


def config_for(cfg: dict, name: str) -> tuple[dict, str]:
    """The project's install entry from projects.json: ({command: argv, timeout}, '') , ({}, '') when there is none, or
    ({}, reason) when it is invalid (shown as a problem, never run)."""
    raw = ((cfg or {}).get("install") or {}).get(name) if isinstance((cfg or {}).get("install"), dict) else None
    if raw is None or raw == {}:
        return {}, ""
    if not isinstance(raw, dict):
        return {}, _INVALID.format("expected an object with «command»")
    cmd = raw.get("command")
    if isinstance(cmd, str) and cmd.strip():
        try:
            argv = shlex.split(cmd, posix=os.name != "nt")      # Windows: keep the backslashes of C:\tools\deploy.bat
        except ValueError as e:
            return {}, _INVALID.format(str(e))
    elif isinstance(cmd, list) and cmd and all(isinstance(x, str) and x for x in cmd):
        argv = list(cmd)
    else:
        return {}, _INVALID.format("«command» must be a non-empty string or list of strings")
    timeout = raw.get("timeout", COMMAND_TIMEOUT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 10 <= timeout <= MAX_TIMEOUT:
        return {}, _INVALID.format(f"«timeout» must be a number of seconds from 10 to {MAX_TIMEOUT}")
    return {"command": argv, "timeout": timeout}, ""


def _method(repo, entry: dict) -> str:
    if entry.get("command"):
        return "command"
    return "compose" if dockerstack.compose_file(str(repo)) else ""


def method_of(repo, entry: dict) -> str:
    """How this project is installed, without running anything: command, compose or '' (code only)."""
    return _method(repo, entry)


def _upstream(repo, branch: str) -> tuple[str, str]:
    """(remote, 'remote/branch') of the branch's upstream, or ('', '')."""
    rc, remote, _ = _git(repo, "config", f"branch.{branch}.remote")
    rc2, up, _ = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if rc != 0 or rc2 != 0 or not remote or remote == "." or not up:
        return "", ""
    return remote, up


def _empty() -> dict:
    return {"ok": False, "problems": [], "notes": [], "branch": "", "upstream": "", "remote_url": "", "ahead": 0, "behind": 0,
            "commits": [], "method": "", "commands": [], "expect": {}}


def plan(repo, entry: dict, config_error: str = "", conflicts=lambda path: []) -> dict:
    """What installing would do. Fetches the upstream; changes nothing in the checkout."""
    out = _empty()
    repo = Path(repo)
    if not repo.is_dir() or _git(repo, "rev-parse", "--git-dir")[0] != 0:
        out["problems"] = ["the project folder is not a git repository"]
        return out
    problems, notes = ([config_error] if config_error else []), []
    branch = _git(repo, "branch", "--show-current")[1]
    if not branch:
        problems.append("the project's checkout is not on a branch (detached HEAD): switch to the branch to install")
    if _git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD")[0] == 0:
        problems.append("a merge is in progress in the project: finish or abort it first")
    remote, upstream = _upstream(repo, branch) if branch else ("", "")
    ahead = behind = 0
    commits, up_head = [], ""
    if branch and not upstream:
        notes.append(f"the branch {branch} has no upstream: the code is not updated, the folder is installed as it is")
    if upstream:
        rc, _, err = _git(repo, "fetch", "--quiet", "--prune", remote, timeout=FETCH_TIMEOUT)   # a deleted remote branch is seen
        if rc != 0:
            problems.append(f"could not fetch from {remote}: " + _last_line(err, "git fetch failed"))
        rc_count, counts, _ = _git(repo, "rev-list", "--left-right", "--count", f"HEAD...{upstream}")
        left, _, right = counts.partition("\t")
        rc_head, up_head, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"{upstream}^{{commit}}")
        if rc_count != 0 or rc_head != 0 or not left.isdigit() or not right.strip().isdigit():
            problems.append(f"could not compare {branch} with {upstream} (was the remote branch deleted?)")
            up_head = ""
        else:
            ahead, behind = int(left), int(right)
        if ahead and behind:
            problems.append(f"{branch} and {upstream} have diverged ({ahead} local and {behind} new commits): "
                            "integrate them by hand first; installing only ever fast-forwards")
        if behind:
            _, log, _ = _git(repo, "log", f"--max-count={MAX_COMMITS}", "--format=%h%x09%s", f"HEAD..{upstream}")
            commits = [{"sha": s, "subject": subj} for s, _, subj in (ln.partition("\t") for ln in log.splitlines() if ln.strip())]
            if _git(repo, "status", "--porcelain", "--untracked-files=no")[1]:
                problems.append("the project's checkout has uncommitted changes (they are yours: commit or stash them first)")
    method = _method(repo, entry)
    if upstream and ahead and not behind and method:
        notes.append(f"{ahead} local commit(s) not pushed to {upstream} are installed too")
    if method == "compose":
        for c in conflicts(repo):
            where = f"from another folder ({c['folder']})" if c.get("folder") else "outside docker compose"
            problems.append(f"the container {c['name']} already exists, started {where}: installing here would collide with "
                            "it. If the project runs from there, give it an install command in projects.json")
    if not method and not behind and not config_error:
        problems.append(f"nothing to install: the code is up to date with {upstream} and there is no way to install it "
                        "(no compose file and no install command in projects.json)" if upstream else
                        "nothing to install: there is no way to install this project "
                        "(no compose file and no install command in projects.json)")
    commands = [f"git merge --ff-only {up_head[:12]}"] if behind and up_head else []
    if method == "compose":
        commands.append("docker compose " + " ".join(BUILD))
    elif method == "command":
        commands.append(shlex.join(entry["command"]))
    url = _git(repo, "remote", "get-url", remote)[1] if remote else ""
    out.update(ok=not problems, problems=problems, notes=notes, branch=branch, upstream=upstream, remote_url=CRED_RE.sub("", url),
               ahead=ahead, behind=behind, commits=commits, method=method, commands=commands, timeout=entry.get("timeout"),
               expect={"branch": branch, "head": _git(repo, "rev-parse", "HEAD")[1], "upstream_head": up_head if behind else "",
                       "method": method, "command": list(entry.get("command") or [])})
    return out


def _tail(text: str) -> str:
    return dockerstack._tail(text)


class Installer:
    """One install at a time per project, in the background; the last result is kept for the page."""

    def __init__(self, run=subprocess.run, docker=dockerstack.docker_bin, spawn=threading.Thread,
                 other_busy=lambda path: None, on_done=lambda path: None):
        self._run, self._docker, self._spawn = run, docker, spawn
        self.other_busy, self.on_done = other_busy, on_done
        self._lock = threading.Lock()
        self._busy: dict = {}       # path -> method running now
        self._last: dict = {}       # path -> {method, ok, steps, output, started, at}
        self._started: dict = {}    # path -> when the running install began
        self._done: dict = {}

    def busy(self, path) -> str | None:
        with self._lock:
            return self._busy.get(str(Path(path)))

    def status(self, path) -> dict:
        key = str(Path(path))
        with self._lock:
            return {"busy": self._busy.get(key), "last": self._last.get(key)}

    def start(self, path, current: dict, expect) -> dict:
        """`current` is a plan made now; `expect` is the one the user confirmed."""
        key = str(Path(path))
        if self.busy(key):
            raise ValueError("this project is already being installed")
        if not isinstance(expect, dict) or current.get("expect") != expect:
            raise ValueError("the project changed since the plan was shown: look at the new plan before confirming")
        if not current.get("ok"):
            raise ValueError((current.get("problems") or ["the install cannot run"])[0])
        method = current["method"]
        if method == "compose" and not self._docker():
            raise ValueError("Docker is not installed on this machine")
        with self._lock:
            if key in self._busy:
                raise ValueError("this project is already being installed")
            self._busy[key] = method or "update"          # marked BEFORE asking Docker: Stacks.start does the same, so
            self._started[key] = time.time()
            self._done[key] = threading.Event()             # two simultaneous clicks cannot both pass
        other = self.other_busy(key)
        if other:
            with self._lock:
                self._busy.pop(key, None)
                self._started.pop(key, None)
                done = self._done.pop(key, None)
            if done:
                done.set()
            raise ValueError(f"the Docker services are being changed ({other}): wait for it to end")
        try:
            self._spawn(target=lambda: self._act(key, dict(current)), daemon=True).start()
        except Exception as e:  # noqa: BLE001  (no thread: release the project, say why)
            self._finish(key, {"method": method, "ok": False, "steps": [], "output": f"could not start: {e}"})
            raise ValueError(f"could not start the install: {e}") from e
        return self.status(path)

    def _act(self, key: str, p: dict) -> None:
        method, steps = p["method"], []
        result = {"method": method, "ok": False, "steps": steps, "output": "the install failed: unexpected error"}
        try:
            up = p["expect"]["upstream_head"]
            if up:
                rc, _, err = _git(key, "merge", "--ff-only", up)
                if rc != 0:
                    result["output"] = "the code could not be fast-forwarded, nothing was installed: " + _last_line(err, "git merge failed")
                    return
                steps.append(f"fast-forwarded {p['branch']} to {up[:12]} ({p['behind']} commit(s))")
            result = {**result, **self._install(key, method, p), "steps": steps}
        except Exception as e:  # noqa: BLE001  (never leave the project «busy» for ever)
            result["output"] = f"the install failed: {type(e).__name__}"
        finally:
            self._finish(key, result)

    def _install(self, key: str, method: str, p: dict) -> dict:
        if not method:
            return {"ok": True, "output": "the code is up to date; there is nothing else to install"}
        if method == "compose":
            cmd, timeout, label = [self._docker() or "docker", "compose", *BUILD], BUILD_TIMEOUT, "docker compose up -d --build"
        else:
            cmd, timeout, label = list(p["expect"]["command"]), p.get("timeout") or COMMAND_TIMEOUT, shlex.join(p["expect"]["command"])
        # output to a file, not pipes: a process the command leaves running in the background (a server it starts) would keep
        # a pipe open and the wait would never end, leaving the project «busy»; no stdin, so nothing waits for input
        with tempfile.TemporaryFile() as log:
            try:
                r = self._run(cmd, cwd=key, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            except subprocess.TimeoutExpired:
                return {"ok": False, "output": f"{label} took too long and was stopped waiting for"}
            except (OSError, subprocess.SubprocessError) as e:
                return {"ok": False, "output": f"could not run {label}: " + _last_line(str(e), "error")}
            log.seek(0)
            text = log.read()[-64000:].decode("utf-8", "replace")
        return {"ok": r.returncode == 0, "output": _tail(text)}

    def _finish(self, key: str, result: dict) -> None:
        with self._lock:
            now = time.time()
            self._last[key] = {**result, "started": self._started.pop(key, now), "at": now}
            self._busy.pop(key, None)
            done = self._done.pop(key, None)
        try:
            self.on_done(key)
        finally:
            if done:
                done.set()

    def wait(self, path, timeout: float) -> None:
        """Tests: wait for the running install of `path` to end."""
        with self._lock:
            done = self._done.get(str(Path(path)))
        if done:
            done.wait(timeout)
