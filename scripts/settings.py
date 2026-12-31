"""Chief settings: vault, project folders, each project's category and the git/GitHub connection.

Everything is saved to projects.json (the file format, LF, written atomically). It never stores secrets: for GitHub it only
shows, via status commands, whether there is a login (account and host) and which credential manager git uses. Logging in is
always up to the user."""
import json
import os
import re
import shutil
import sys
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chief
import modelsettings
import profiles

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,60}\.[a-z]{2,}$")
MAX_HOSTS = 12


# ---------------------------------------------------------------- saving
def _save(patch) -> dict:
    """Save some keys of projects.json and put them in effect. A function gets the file as it is now and returns them: a list is always
    changed on what the file has, never on what is in memory, which would lose what the user wrote by hand meanwhile."""
    with chief.config_edit() as fresh:
        patch = patch(fresh) if callable(patch) else patch
        chief._write_config({**fresh, **patch})
        chief.CFG = {**chief.CFG, **patch}
    return patch


def _project(name: str) -> dict:
    p = next((x for x in chief.load_projects() if x["name"] == name), None)
    if p is None:
        raise ValueError("unknown project")
    return p


clean_domain = chief.clean_domain


# ---------------------------------------------------------------- each project's category
def set_domain(name: str, raw) -> dict:
    """A project's category, a Chief setting (empty = the vault hub's own applies again). The vault is not touched."""
    p = _project(name)
    dom = clean_domain(raw)
    _save(lambda fresh: {"domains": {**{k: v for k, v in (fresh.get("domains") or {}).items() if k != name}, **({name: dom} if dom else {})}})
    return {"name": name, "domain": dom or p["domain"]}


# ---------------------------------------------------------------- each project's git remote
def get_remote(name: str) -> dict:
    """The project's git remote, for its page (read-only, no credentials in the shown URL)."""
    p = _project(name)
    return git_remote(p["path"])


def set_remote(name: str, url) -> dict:
    """Change the project's origin remote (the user's own repo; no credentials are stored or echoed).
    An empty url removes it. This touches only the local git config of the project's folder, never the network."""
    p = _project(name)
    path = p["path"]
    if not (Path(path) / ".git").exists():
        raise ValueError("this project is not a git repository")
    u = (url or "").strip()
    if u:
        if " " in u or "\x00" in u or len(u) > 400:
            raise ValueError("give the full remote URL (https://host/owner/repo or git@host:owner/repo)")
        _run(["git", "-C", path, "remote", "set-url", "origin", u], timeout=10)
    else:
        _run(["git", "-C", path, "remote", "remove", "origin"], timeout=10)
    shown, host = clean_remote(_run(["git", "-C", path, "remote", "get-url", "origin"], timeout=4).strip())
    return {"name": name, "remote": shown, "host": host, "git": True}


# ---------------------------------------------------------------- vault and folders
def _guard(path: Path) -> None:
    low = chief.norm(path)
    if len(path.parts) <= 1:
        raise ValueError("a drive root is not accepted")
    if path.name.lower() in chief.SENSITIVE_DIRS or any(x in low for x in chief.SENSITIVE_PARTS):
        raise ValueError("sensitive folder (keys, secrets or personal documents): not adding it")
    if chief._inside(path, chief.ROOT) or chief._inside(path, chief.HOME):
        raise ValueError("this is the Chief (or inside it): the Chief does not launch workers in it")


def _dir(raw) -> Path:
    text = raw.strip().strip('"').strip("'").strip() if isinstance(raw, str) else ""
    if not text or len(text) > 400 or "\x00" in text:
        raise ValueError("give the full path of the folder")
    if not Path(text).is_absolute():
        raise ValueError("the path must be absolute (e.g. D:/Projects/my-repo)")
    path = Path(text)
    if not path.is_dir():
        raise ValueError("that folder does not exist (or is not a folder)")
    return path.resolve()


def set_vault(raw) -> dict:
    if raw is None or (isinstance(raw, str) and not raw.strip()):     # the vault is optional: empty turns it off
        _save({"vault": ""})
        return {"vault": "", "restart": True}
    path = _dir(raw)
    _guard(path)
    if not ((path / "wiki").is_dir() or (path / "00-Index.md").is_file()):
        raise ValueError("this does not look like a vault: the wiki folder or the 00-Index.md file is missing")
    _save({"vault": str(path).replace("\\", "/")})
    return {"vault": str(path), "restart": True}


def add_root(raw) -> dict:
    path = _dir(raw)
    _guard(path)
    if chief._inside(path, chief.VAULT):
        raise ValueError("this is the Vault (or inside it): knowledge lives there, it is not a project")
    stored = str(path).replace("\\", "/")

    def change(fresh: dict) -> dict:
        roots = fresh.get("roots") or []
        if any(chief.norm(r) == chief.norm(stored) for r in roots):
            raise ValueError("that folder is already in the list")
        return {"roots": [*roots, stored]}
    return _save(change)


def remove_root(raw) -> dict:
    def change(fresh: dict) -> dict:
        have = fresh.get("roots") or []
        roots = [r for r in have if chief.norm(r) != chief.norm(raw or "")]
        if len(roots) == len(have):
            raise ValueError("that folder is not in the list")
        if not roots:
            raise ValueError("at least one projects folder must remain (it is where repos are cloned)")
        return {"roots": roots}
    return _save(change)


def set_ignored(name: str, ignored: bool) -> dict:
    return _save(lambda fresh: {"ignore": [*(x for x in fresh.get("ignore") or [] if x != name), *([name] if ignored else [])]})


def remove_project(name: str) -> dict:
    """Take a project off the list: an extra stops being one; a child of a projects folder becomes ignored. Nothing is deleted from disk."""
    p = _project(name)
    n = chief.norm(p["path"])

    def change(fresh: dict) -> dict:
        have, folder = fresh.get("extras") or [], Path(p["path"])
        extras = [x for x in have if chief.norm(x) != n]
        if len(extras) != len(have):
            return {"extras": extras}
        if any(chief.norm(folder.parent) == chief.norm(r) for r in chief.CFG["roots"]):
            return {"ignore": [*(x for x in fresh.get("ignore") or [] if x != folder.name), folder.name]}
        raise ValueError("I could not tell where this project comes from")
    return {"removed": name, "how": "extra" if "extras" in _save(change) else "ignored"}


def move_extra(name: str, raw) -> dict:
    """Change the path of a hand-added project (an extra). Those coming from a projects folder are changed by moving the folder on disk."""
    p = _project(name)
    old = chief.norm(p["path"])
    if not any(chief.norm(x) == old for x in chief.CFG["extras"]):
        raise ValueError("this project comes from a projects folder: move the folder on disk")
    saved = chief.CFG
    chief.CFG = {**saved, "extras": [x for x in saved["extras"] if chief.norm(x) != old]}
    try:
        new = chief.check_new_project_path(raw)
    finally:
        chief.CFG = saved
    stored = str(new).replace("\\", "/")

    def change(fresh: dict) -> dict:
        have = fresh.get("extras") or []
        if not any(chief.norm(x) == old for x in have):
            raise ValueError("unknown project")            # taken off the file by hand meanwhile
        return {"extras": [stored if chief.norm(x) == old else x for x in have]}
    _save(change)
    return {"name": name, "path": stored}


def set_clone_hosts(raw) -> dict:
    items = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw or ""))
    hosts = []
    for h in items:
        h = str(h).strip().lower()
        if not h:
            continue
        if not HOST_RE.match(h):
            raise ValueError(f"invalid host: {h}")
        if h not in hosts:
            hosts.append(h)
    if not hosts or len(hosts) > MAX_HOSTS:
        raise ValueError(f"give between 1 and {MAX_HOSTS} hosts (e.g. github.com)")
    _save({"clone_hosts": hosts})
    return {"hosts": hosts}


# ---------------------------------------------------------------- plan usage and usage limits
def set_resume_after_limit(raw) -> dict:
    on = raw is True
    _save({"resume_after_limit": on})
    return {"resume_after_limit": on}


def set_account_week(name, raw) -> dict:
    """How much of an account's week the Chief's workers may use (1 to 100 %; empty: all of it). In effect at once."""
    raw = raw.strip() if isinstance(raw, str) else raw
    if raw in (None, ""):
        percent = None
    elif isinstance(raw, bool) or not str(raw).isdecimal() or not 1 <= int(raw) <= 100:
        raise ValueError("the percentage must be a whole number from 1 to 100, or empty")
    else:
        percent = int(raw)

    def patch(fresh: dict) -> dict:
        entries = fresh.get("accounts")
        if chief.accounts.problem(fresh) or not any(a["name"] == name for a in chief.accounts.load(fresh)):
            raise ValueError("unknown account")
        limit = {} if percent is None else {"max_week_percent": percent}
        return {"accounts": [{**{k: v for k, v in e.items() if k != "max_week_percent"}, **limit} if e["name"].strip() == name else e for e in entries]}

    _save(patch)
    chief.ACCOUNTS.changed()
    return {"name": name, "max_week": percent}


def set_auto_trust_state(raw) -> dict:
    """Whether the Chief trusts its own state folder in Claude Code by itself (never any other folder)."""
    on = raw is True
    _save({"auto_trust_state": on})
    return {"auto_trust_state": on}


def claude_settings_path() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def _quote(cmd: str) -> str:
    return '"' + re.sub(r'([\\"$`])', r"\\\1", cmd) + '"'


def _ours(cmd) -> bool:
    return isinstance(cmd, str) and "chief.py" in cmd and " statusline" in cmd


def statusline_command(previous: str = "") -> str:
    base = f'"{Path(sys.executable).as_posix()}" "{(Path(chief.ROOT) / "scripts" / "chief.py").as_posix()}" statusline'
    return f"{base} --then {_quote(previous)}" if previous else base


def _read_claude_settings(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read Claude Code settings: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("Claude Code settings are not a JSON object")
    return data


def _write_claude_settings(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".chief-backup"))
    tmp = path.with_name(path.name + ".chief-tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def plan_connection() -> str:
    """'connected' (our status line is set), 'other' (the user has their own), 'none' or 'unreadable'."""
    try:
        sl = _read_claude_settings(claude_settings_path()).get("statusLine")
    except ValueError:
        return "unreadable"
    cmd = sl.get("command") if isinstance(sl, dict) else None
    return "connected" if _ours(cmd) else "other" if cmd else "none"


def connect_plan() -> dict:
    """Set the Chief as Claude Code's status line (an existing one keeps running first). The user's click is the consent; a
    backup of the file is left next to it."""
    path = claude_settings_path()
    data = _read_claude_settings(path)
    sl = data.get("statusLine") if isinstance(data.get("statusLine"), dict) else {}
    old = sl.get("command") if isinstance(sl.get("command"), str) else ""
    if _ours(old):
        return {"connection": "connected"}
    if sl and sl.get("type", "command") != "command":
        raise ValueError("your status line is not a command; connect it by hand (see `chief.py plan`)")
    _save({"statusline_previous": old})
    data["statusLine"] = {**sl, "type": "command", "command": statusline_command(old)}
    _write_claude_settings(path, data)
    return {"connection": "connected"}


def disconnect_plan() -> dict:
    path = claude_settings_path()
    data = _read_claude_settings(path)
    sl = data.get("statusLine")
    if isinstance(sl, dict) and _ours(sl.get("command")):
        old = chief.CFG.get("statusline_previous") or ""
        if old:
            data["statusLine"] = {**sl, "command": old}
        else:
            data.pop("statusLine")
        _write_claude_settings(path, data)
    return {"connection": plan_connection()}


# ---------------------------------------------------------------- git and GitHub (read-only, no secrets)
def _run(cmd: list, cwd=None, timeout: int = 8) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW)
        return (r.stdout + "\n" + r.stderr) if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def clean_remote(url: str) -> tuple[str, str]:
    """(text to show, host) for a remote URL, without any user or password the URL carries."""
    u = (url or "").strip()
    m = re.match(r"^[a-z+]+://(?:[^@/]*@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", u, re.I) or re.match(r"^[\w.-]+@([^:]+):(.+?)(?:\.git)?$", u)
    return (f"{m.group(1).lower()}/{m.group(2)}", m.group(1).lower()) if m else ("", "")


def git_remote(path: str) -> dict:
    if not (Path(path) / ".git").exists():
        return {"remote": "", "host": "", "git": False}
    shown, host = clean_remote(_run(["git", "-C", path, "remote", "get-url", "origin"], timeout=4).strip())
    return {"remote": shown, "host": host, "git": True}


_gh = {"at": 0.0, "val": None}
_gh_lock = threading.Lock()


def github_status() -> dict:
    """Is there `gh` and a login? Which credential manager does git use? Only names and account: never tokens (cached for 60 s)."""
    with _gh_lock:
        if _gh["val"] is not None and time.monotonic() - _gh["at"] < 60:
            return _gh["val"]
        gh = shutil.which("gh")
        text = _run([gh, "auth", "status", "--hostname", "github.com"]) if gh else ""
        m = re.search(r"Logged in to github\.com (?:account|as) (\S+)", text)
        helpers = [h.strip() for h in _run(["git", "config", "--get-all", "credential.helper"], timeout=4).splitlines() if h.strip()]
        val = {"gh": bool(gh), "logged_in": bool(m), "account": m.group(1) if m else "", "helpers": helpers[:4]}
        _gh.update(at=time.monotonic(), val=val)
        return val


def hosts() -> list:
    return list(chief.CFG.get("clone_hosts") or chief.CLONE_HOSTS)


def snapshot() -> dict:
    projs = chief.load_projects()
    extras = {chief.norm(x) for x in chief.CFG["extras"]}
    with ThreadPoolExecutor(max_workers=8) as ex:
        remotes = list(ex.map(lambda p: git_remote(p["path"]), projs))
    domains = chief.CFG.get("domains", {})
    rows = []
    for p, g in zip(projs, remotes):
        over = domains.get(p["name"], "")
        rows.append({"name": p["name"], "path": p["path"], "domain": over or p["domain"], "from_vault": p.get("hub_domain", ""),
                     "custom": bool(over), "kind": "extra" if chief.norm(p["path"]) in extras else "root", "hub": bool(p["hub"]), **g})
    known = sorted({r["domain"] for r in rows if r["domain"]} | {h["domain"] for h in chief.hubs() if h["domain"]})
    return {"vault": chief.CFG.get("vault") or "", "roots": list(chief.CFG["roots"]), "ignore": list(chief.CFG["ignore"]),
            "hosts": hosts(), "plan": {"resume_after_limit": chief.CFG.get("resume_after_limit", True), "connection": plan_connection(),
                                        "accounts": [{"name": a["name"], "max_week": a.get("max_week")} for a in chief.accounts.load(chief.CFG)]},
            "auto_trust_state": chief.CFG.get("auto_trust_state", True), "models": modelsettings.view(),
            "profiles": profiles.view(),
            "domains": known, "projects": rows, "github": github_status()}
