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
the dashboard never writes it to, so the page cannot make the server run a command of its choosing.

After a successful install step the project's `verify` command says whether the service came up (`installverify`). A compose
project without one gets the default verification (`composecheck`: every service stays up); a project with its own install
command and no `verify` cannot be checked, and both the plan and the result say so (`effective`). If it did not come up, `back_to` works out which commit to go back to and the exact commands; nothing here ever runs
them. The result, whatever happens to this process meanwhile, is kept in `installlog`. `verify_plan` / `Installer.verify` repeat
only the verification.

States of a result: failed, unverified (installed, no `verify`), verified, verify-failed, moved (the HEAD changed meanwhile, so
nothing can be said of the commit), unfinished (installed, but the verification did not end) and unknown (this process ended
during the install step)."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import dockerstack
import home
import installverify
import projcommand
from installlog import FAILED, INSTALLED, VERIFIED, InstallLog
from integrate import CRED_RE, _git, _last_line

FETCH_TIMEOUT = 90
BUILD_TIMEOUT = 3600            # `up -d --build` builds every image of the project
COMMAND_TIMEOUT = 900
MAX_TIMEOUT = 3600
VERIFY_TIMEOUT = 120            # the whole verification, all its attempts included
MAX_VERIFY_TIMEOUT = 900
MAX_COMMITS = 30
BUILD = ["up", "-d", "--build"]
SHORT = 12                      # characters of a commit shown and used in the commands
AGAIN = ("verify-failed", "unfinished", "unverified", "unknown")      # the results whose verification can be run (again)
_ON_DISK = {"installing": "unknown", "verifying": "unfinished"}       # left by a process that ended in the middle: what it means
CONFIG_UNREADABLE = "projects.json cannot be read: fix it first (nothing is installed or verified until then)"
VERIFY_EXAMPLE = '"verify": {"command": "curl -fsS http://localhost:8000/health", "timeout": 120}'
# What a compose project without a `verify` is checked with. A fixed script of the Chief's, never read from projects.json.
DEFAULT_VERIFY = {"command": [sys.executable, str(Path(__file__).resolve().parent / "composecheck.py")], "timeout": VERIFY_TIMEOUT,
                  "default": True}


def _verify_of(raw) -> tuple[dict, str]:
    """The `verify` of an install entry: ({command: argv, timeout}, '') or ({}, reason)."""
    if not isinstance(raw, dict):
        return {}, "«verify» must be an object with «command»"
    unknown = sorted(str(k) for k in raw if k not in ("command", "timeout"))
    if unknown:
        return {}, f"«verify» has an unknown field: {unknown[0]}"
    argv, why = projcommand.argv_of(raw.get("command"), "verify.command")
    if why:
        return {}, why
    timeout = raw.get("timeout", VERIFY_TIMEOUT)
    if not projcommand.is_seconds(timeout, 10, MAX_VERIFY_TIMEOUT):
        return {}, f"«verify.timeout» must be a number of seconds from 10 to {MAX_VERIFY_TIMEOUT}"
    return {"command": argv, "timeout": timeout}, ""


def config_for(cfg: dict, name: str) -> tuple[dict, str]:
    """The project's install entry from projects.json: ({command: argv, timeout, verify: {command: argv, timeout}}, ''), with only
    the keys that were configured, ({}, '') when there is none, or ({}, reason) when it is invalid (shown as a problem, never run)."""
    section = (cfg or {}).get("install")
    raw = section.get(name) if isinstance(section, dict) else None
    if not isinstance(raw, dict) or "command" in raw or not ("verify" in raw or "timeout" in raw):
        entry, err = projcommand.entry_for(cfg, "install", name, COMMAND_TIMEOUT, MAX_TIMEOUT)
        if err or not entry or "verify" not in raw:
            return entry, err
    elif "timeout" in raw:
        return {}, projcommand.invalid("install", "«timeout» without «command»: docker compose does not use it")
    else:
        entry = {}
    verify, why = _verify_of(raw["verify"])
    return ({}, projcommand.invalid("install", why)) if why else ({**entry, "verify": verify}, "")


def read_config(home_dir) -> tuple[dict, str]:
    """(projects.json, '') or ({}, reason) when the file is there and cannot be read: it must not look like «no verify», nor
    like «no install command» (`home.read_config` would fall back to the example). No file yet: the example's defaults."""
    try:
        cfg = home.read_strict(home_dir)
    except ValueError:
        return {}, CONFIG_UNREADABLE
    return (home.read_config(home_dir) if cfg is None else cfg), ""


def _method(repo, entry: dict) -> str:
    if entry.get("command"):
        return "command"
    return "compose" if dockerstack.compose_file(str(repo)) else ""


def method_of(repo, entry: dict) -> str:
    """How this project is installed, without running anything: command, compose or '' (code only)."""
    return _method(repo, entry)


def is_app(repo) -> bool:
    """The Chief's own folder: installing it restarts the Chief, so nothing can be verified afterwards."""
    return Path(repo).resolve() == home.APP_ROOT.resolve()


def effective(repo, entry: dict, error: str) -> dict:
    """The install entry as it is used, a new object: what `verification` this project gets (own, default, none, self, code, or ""
    when the entry is invalid) and, for the default one, its `verify`. The one place that decides it."""
    if error:
        kind = ""
    elif not _method(repo, entry):
        kind = "code"
    elif entry.get("verify"):
        kind = "own"
    elif is_app(repo):
        kind = "self"
    else:
        kind = "default" if _method(repo, entry) == "compose" else "none"
    extra = {"verify": dict(DEFAULT_VERIFY)} if kind == "default" else {}
    return {**entry, **extra, "verification": kind}


def _redo(last: dict, verify: dict) -> bool:
    """Passed only the default verification, and there is now an own one to run."""
    return bool(last.get("state") == "verified" and last.get("default") and verify and not verify.get("default"))


def can_verify(last: dict | None, verify: dict, method: str) -> bool:
    """Is «Verify again» offered for the last install?"""
    if not (last and verify and method) or last.get("moved"):
        return False
    return last.get("state") in AGAIN or _redo(last, verify)


def _upstream(repo, branch: str) -> tuple[str, str]:
    """(remote, 'remote/branch') of the branch's upstream, or ('', '')."""
    rc, remote, _ = _git(repo, "config", f"branch.{branch}.remote")
    rc2, up, _ = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if rc != 0 or rc2 != 0 or not remote or remote == "." or not up:
        return "", ""
    return remote, up


def _empty() -> dict:
    return {"ok": False, "problems": [], "notes": [], "branch": "", "upstream": "", "remote_url": "", "ahead": 0, "behind": 0,
            "commits": [], "method": "", "commands": [], "verify": None, "verification": "", "expect": {}}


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
    if method == "compose" and not config_error:
        for c in conflicts(repo):
            where = f"from another folder ({c['folder']})" if c.get("folder") else "outside docker compose"
            problems.append(f"the container {c['name']} already exists, started {where}: installing here would collide with "
                            "it. If the project runs from there, give it an install command and a «verify» in projects.json")
    if not method and not behind and not config_error:
        problems.append(f"nothing to install: the code is up to date with {upstream} and there is no way to install it "
                        "(no compose file and no install command in projects.json)" if upstream else
                        "nothing to install: there is no way to install this project "
                        "(no compose file and no install command in projects.json)")
    verify = entry.get("verify") or {}
    if verify and not method:
        notes.append("the verification does not run: installing this project only updates the code")
        verify = {}
    commands = [f"git merge --ff-only {up_head[:12]}"] if behind and up_head else []
    if method == "compose" and not config_error:          # with a broken entry, how it installs is not known
        commands.append("docker compose " + " ".join(BUILD))
    elif method == "command":
        commands.append(shlex.join(entry["command"]))
    url = _git(repo, "remote", "get-url", remote)[1] if remote else ""
    out.update(ok=not problems, problems=problems, notes=notes, branch=branch, upstream=upstream, remote_url=CRED_RE.sub("", url),
               ahead=ahead, behind=behind, commits=commits, method=method, commands=commands, timeout=entry.get("timeout"),
               verify=_shown(verify) if verify else None, verification=entry.get("verification", ""),
               expect={"branch": branch, "head": _git(repo, "rev-parse", "HEAD")[1], "upstream_head": up_head if behind else "",
                       "method": method, "command": list(entry.get("command") or []), "verify": dict(verify)})
    return out


def _shown(verify: dict) -> dict:
    """A `verify` as a plan shows it: the default one is described in words, never by the path of the Chief's script."""
    if verify.get("default"):
        return {"command": "", "timeout": verify["timeout"], "default": True}
    return {"command": shlex.join(verify["command"]), "timeout": verify["timeout"]}


def _tail(text: str) -> str:
    return dockerstack._tail(text)


def _quote(argv: list) -> str:
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def _head(repo) -> str:
    return _git(repo, "rev-parse", "HEAD")[1]


def install_argv(method: str, command: list) -> list:
    """The install step as the user would type it."""
    return ["docker", "compose", *BUILD] if method == "compose" else list(command)


def back_to(repo, log: InstallLog, last: dict, argv: list) -> dict | None:
    """The commit to go back to from the install `last` and the commands to do it, or None when none is known. Only read: going
    back is the user's to do. `argv`: the install command that ends step 1. Step 2 returns to the branch."""
    current = last["commit"]
    for c in log.candidates(repo, current):
        if _git(repo, "cat-file", "-e", c["commit"] + "^{commit}")[0] != 0:
            continue                                    # rewritten history: it is not there any more
        rc, n, _ = _git(repo, "rev-list", "--count", f"{c['commit']}..{current}")
        short = c["commit"][:SHORT]
        return {"commit": short, "state": c["state"], "default": bool(c.get("default")), "at": c["at"], "undone": int(n) if rc == 0 and n.isdigit() else None,
                "step1": [_quote(["cd", str(repo)]), _quote(["git", "switch", "--detach", short]), _quote(argv)],
                "step2": [_quote(["git", "switch", last["branch"]])], "computed": time.time()}
    return None


def verify_plan(repo, entry: dict, config_error: str, last: dict | None) -> dict:
    """What «Verify again» would check: only the verification command, on the commit of the last install. Changes nothing."""
    last, verify, method = last or {}, entry.get("verify") or {}, _method(repo, entry)
    head, branch, state = _head(repo), _git(repo, "branch", "--show-current")[1], last.get("state", "")
    problems = [config_error] if config_error else []
    if not verify and not config_error:
        problems.append("this project has no verification command in projects.json")
    if not method and not config_error:
        problems.append("installing this project only updates the code: there is nothing to verify")
    if not last:
        problems.append("there is no install of this project to verify")
    elif last.get("moved") or state == "moved":
        problems.append("the code changed during the install: install again")
    elif state == "verified":
        if not _redo(last, verify):
            problems.append("the last install was already verified")
    elif state not in AGAIN:
        problems.append("the last install failed: install again")
    if not branch:
        problems.append("the project's checkout is not on a branch (detached HEAD): switch to the branch to verify")
    if last and head != last.get("commit"):
        problems.append("the project's commit is not the one that was installed: install again")
    shown = _shown(verify) if verify else {"command": "", "timeout": None}
    return {"ok": not problems, "problems": problems, **shown,
            "commit": str(last.get("commit") or "")[:SHORT], "subject": _git(repo, "log", "-1", "--format=%s")[1], "branch": branch,
            "unknown": state == "unknown",
            "expect": {"commit": last.get("commit"), "started": last.get("started"), "head": head, "state": state, "verify": dict(verify),
                       "install": install_argv(method, entry.get("command") or [])}}


def _result(p: dict) -> dict:
    """What is known of an install before it does anything (`p`: its plan)."""
    return {"method": p["method"], "ok": False, "state": "failed", "steps": [], "output": "the install failed: unexpected error",
            "commit": "", "branch": p["branch"], "dirty": False, "moved": False, "once": False, "cut": 0, "back": None,
            "default": False, "services": "", "unchecked": p.get("verification") == "none"}


class Installer:
    """One install (or «Verify again») at a time per project, in the background; the last result is kept for the page."""

    def __init__(self, run=subprocess.run, docker=dockerstack.docker_bin, spawn=threading.Thread,
                 other_busy=lambda path: None, on_done=lambda path: None, log: InstallLog | None = None,
                 verifier=installverify.run, on_phase=lambda path: None):
        self._run, self._docker, self._spawn, self._verifier = run, docker, spawn, verifier
        self.other_busy, self.on_done, self.on_phase = other_busy, on_done, on_phase
        self.log = log or InstallLog()
        self._lock = threading.Lock()
        self._busy: dict = {}       # path -> method running now
        self._phase: dict = {}      # path -> installing | verifying, while busy
        self._last: dict = {}       # path -> the last result (see the states above), with `started` and `at`
        self._started: dict = {}    # path -> when the running install began
        self._done: dict = {}

    def busy(self, path) -> str | None:
        with self._lock:
            return self._busy.get(str(Path(path)))

    def status(self, path) -> dict:
        """{busy, phase, last}. Runs no command. Without a result in memory (the Chief restarted) `last` comes from the log."""
        key = str(Path(path))
        with self._lock:
            busy = self._busy.get(key)
            return {"busy": busy, "phase": self._phase.get(key, ""), "last": self._last.get(key) if busy else self._known(key)}

    def _known(self, key: str) -> dict | None:
        """The last result. One that another process left in the middle says so. The caller holds the lock."""
        if key in self._last:
            return self._last[key]
        last = self.log.last(key)
        left = _ON_DISK.get((last or {}).get("state", ""))
        return {**last, "state": left, "ok": False} if left else last

    def _reserve(self, key: str, what: str, phase: str, started: float | None = None) -> None:
        """Mark the project busy, or raise ValueError. Marked BEFORE asking Docker: Stacks.start does the same, so two
        simultaneous clicks cannot both pass."""
        with self._lock:
            if key in self._busy:
                raise ValueError("this project is already being installed")
            self._busy[key], self._phase[key] = what, phase
            self._started[key] = time.time() if started is None else started
            self._done[key] = threading.Event()
        other = self.other_busy(key)
        if other:
            self._release(key)
            raise ValueError(f"the Docker services are being changed ({other}): wait for it to end")

    def _release(self, key: str) -> None:
        """Free the project without a result."""
        with self._lock:
            for state in (self._busy, self._phase, self._started):
                state.pop(key, None)
            done = self._done.pop(key, None)
        if done:
            done.set()

    @staticmethod
    def _confirmed(current: dict, expect, cannot: str) -> None:
        if not isinstance(expect, dict) or current.get("expect") != expect:
            raise ValueError("the project changed since the plan was shown: look at the new plan before confirming")
        if not current.get("ok"):
            raise ValueError((current.get("problems") or [cannot])[0])

    def start(self, path, current: dict, expect) -> dict:
        """`current` is a plan made now; `expect` is the one the user confirmed."""
        key = str(Path(path))
        if self.busy(key):
            raise ValueError("this project is already being installed")
        self._confirmed(current, expect, "the install cannot run")
        method = current["method"]
        if method == "compose" and not self._docker():
            raise ValueError("Docker is not installed on this machine")
        self._reserve(key, method or "update", "installing")
        try:
            self._spawn(target=lambda: self._act(key, dict(current)), daemon=True).start()
        except Exception as e:  # noqa: BLE001  (no thread: release the project, say why)
            self._finish(key, {**_result(current), "output": f"could not start: {e}"})
            raise ValueError(f"could not start the install: {e}") from e
        return self.status(path)

    def verify(self, path, current: dict, expect) -> dict:
        """«Verify again»: repeat only the verification of the last install. `current` is a `verify_plan` made now."""
        key = str(Path(path))
        if self.busy(key):
            raise ValueError("this project is already being installed")
        self._confirmed(current, expect, "the verification cannot run")
        self._reserve(key, "verify", "verifying", expect["started"])
        with self._lock:
            last = self._known(key) or {}
        if (last.get("state"), last.get("started")) != (expect["state"], expect["started"]):       # another run ended meanwhile
            self._release(key)
            raise ValueError("the project changed since the plan was shown: look at the new plan before confirming")
        try:
            self._spawn(target=lambda: self._act_again(key, last, dict(expect)), daemon=True).start()
        except Exception as e:  # noqa: BLE001  (nothing ran: the last result still holds)
            self._release(key)
            raise ValueError(f"could not start the verification: {e}") from e
        return self.status(path)

    def _act(self, key: str, p: dict) -> None:
        last = _result(p)
        try:
            for last in self._steps(key, p, last):     # each step's result, so a surprise keeps what was already known
                pass
        except Exception as e:  # noqa: BLE001  (never leave the project «busy» for ever)
            last = self._broken(key, last, e)
        finally:
            self._finish(key, last)

    def _act_again(self, key: str, last: dict, expect: dict) -> None:
        stale = {"ok": False, "moved": False, "once": False, "cut": 0, "back": None, "default": False, "services": "", "unchecked": False}
        last = {**last, **stale, "output": "" if last["state"] == "verify-failed" else last["output"]}
        try:
            # until it passes nothing says an install with an unknown result ended: a restart must still read «unknown»
            self.log.set_last(key, {**last, "state": "installing" if last["state"] == "unknown" else "verifying"})
            last = self._check(key, last, expect["verify"], expect["install"])
        except Exception as e:  # noqa: BLE001
            last = self._broken(key, last, e)
        finally:
            self._finish(key, last)

    def _broken(self, key: str, last: dict, e: Exception) -> dict:
        with self._lock:
            verifying = self._phase.get(key) == "verifying"
        if verifying:
            return {**last, "ok": False, "state": "unfinished", "output": f"the verification stopped: {type(e).__name__}"}
        return {**last, "ok": False, "state": "failed", "output": f"the install failed: {type(e).__name__}"}

    def _steps(self, key: str, p: dict, last: dict):
        """The install, one result at a time; the last one yielded is the final one."""
        up, verify, method = p["expect"]["upstream_head"], p["expect"]["verify"], p["method"]
        if up:
            rc, _, err = _git(key, "merge", "--ff-only", up)
            if rc != 0:
                yield {**last, "output": "the code could not be fast-forwarded, nothing was installed: " + _last_line(err, "git merge failed")}
                return
            self.log.note_before(key, p["expect"]["head"])
            last = {**last, "steps": [f"fast-forwarded {p['branch']} to {up[:12]} ({p['behind']} commit(s))"]}
        commit = _head(key)
        last = {**last, "commit": commit, "dirty": bool(_git(key, "status", "--porcelain", "--untracked-files=no")[1])}
        yield last
        now = {"started": self._started[key], "at": time.time()}
        self.log.set_last(key, {**last, **now, "state": "installing", "output": ""})
        done = self._install(key, method, p)
        last = {**last, "ok": done["ok"], "output": done["output"]}
        if not done["ok"]:
            yield last
            return
        moved = _head(key) != commit
        entered = not moved and self.log.mark(key, commit, INSTALLED)
        if moved or not verify:
            yield {**last, "ok": not verify, "state": "moved" if verify else "unverified", "moved": moved}
            return
        with self._lock:
            self._phase[key] = "verifying"
        self.log.set_last(key, {**last, **now, "ok": False, "state": "verifying"})
        try:
            self.on_phase(key)
        except Exception:  # noqa: BLE001  (the page only finds out later)
            traceback.print_exc(file=sys.stderr)
        yield last
        yield self._check(key, last, verify, install_argv(method, p["expect"]["command"]), entered)

    def _check(self, key: str, last: dict, verify: dict, argv: list, entered: bool = False) -> dict:
        """Verify the installed commit and remember what came out. `argv`: the install command to show if it fails; `entered`:
        this install is what put the commit in the history."""
        res = self._verifier(list(verify["command"]), key, verify["timeout"])
        if _head(key) != last["commit"]:                # which commit answered is not known
            if entered:
                self.log.forget(key, last["commit"])
            return {**last, "ok": False, "state": "moved", "moved": True}
        default = bool(verify.get("default"))
        self.log.mark(key, last["commit"], VERIFIED if res["ok"] else FAILED, default=default)
        last = {**last, "default": default}
        if res["ok"]:                                   # the install's output stays; the services have a field of their own
            return {**last, "ok": True, "state": "verified", "services": res["output"] if default else ""}
        return {**last, "ok": False, "state": "verify-failed", "output": res["output"], "once": res["once"], "cut": res["cut"],
                "back": back_to(key, self.log, last, argv)}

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
        why = ""
        if method == "compose" and r.returncode != 0:   # an error about a file Compose cannot read may quote the environment
            why = dockerstack.unreadable(key, self._run, cmd[0])
        return {"ok": r.returncode == 0, "output": why or _tail(text)}

    def _finish(self, key: str, result: dict) -> None:
        now = time.time()
        with self._lock:
            result = {**result, "started": self._started.get(key, now), "at": now}
        self.log.set_last(key, result)                  # before the project is free: nobody reads «installing» from an install that ended
        with self._lock:
            self._last[key] = result
            for state in (self._busy, self._phase, self._started):
                state.pop(key, None)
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
