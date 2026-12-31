"""The user's Claude accounts, when there is more than one: an account is a Claude Code config folder with its own login.

`accounts` in projects.json, in order of preference: `[{"name": "Account 1"}, {"name": "Account 2", "config_dir": "~/.claude-2"}]`.
One entry has no `config_dir`: the normal account, for which `CLAUDE_CONFIG_DIR` is NOT set (naming `~/.claude` there makes Claude Code look
for another `.claude.json`). `"max_week_percent": 95` keeps the rest of an account's week for the user: from there on no worker starts there. A launch uses the first account that is logged in and not at a limit. Pure rules only: nothing here runs a
command, and no login or token is ever read (the user logs in; only the account's name is stored or shown)."""
import os
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

MAX_NAME = 40
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def usage_file(name: str) -> str:
    """Where an account's percentages are kept, in the state folder."""
    return f"plan_usage.{slug(name)}.json"


def _key(folder) -> str:
    return os.path.normcase(os.path.normpath(str(folder)))


def _default_folder() -> Path:
    return Path.home() / ".claude"


def _read(cfg: dict) -> tuple:
    """(accounts, why they are refused). One bad entry refuses the list: guessing could run a worker on the wrong account."""
    raw = cfg.get("accounts")
    if not raw:
        return [], ""
    if not isinstance(raw, list):
        return [], "«accounts» must be a list"
    out, slugs, folders = [], set(), set()
    for item in raw:
        name = item.get("name") if isinstance(item, dict) else None
        name = name.strip() if isinstance(name, str) else ""
        if not slug(name) or len(name) > MAX_NAME or _CONTROL.search(name):
            return [], f"every account needs a name with letters or digits, {MAX_NAME} characters at most"
        if slug(name) in slugs:
            return [], f"two accounts are called «{name}» (or almost)"
        folder = item.get("config_dir")
        if folder is not None:
            try:
                folder = Path(folder).expanduser() if isinstance(folder, str) and folder.strip() else None
            except RuntimeError:                                   # «~somebody» who does not exist here
                folder = None
            if folder is None or not folder.is_absolute():
                return [], f"«{name}»: config_dir must be a full path (~ is accepted)"
            if _key(folder) == _key(_default_folder()):
                return [], f"«{name}»: leave config_dir out for the normal account"
        key = _key(folder) if folder else ""
        if key in folders:
            return [], f"«{name}» uses the same folder as another account" if key else "only one account may have no config_dir"
        most = item.get("max_week_percent")
        if most is not None and (type(most) is not int or not 1 <= most <= 100):
            return [], f"«{name}»: max_week_percent must be a whole number from 1 to 100"
        slugs.add(slug(name))
        folders.add(key)
        out.append({"name": name, "config_dir": folder, **({"max_week": most} if most is not None else {})})
    if "" not in folders:
        return [], "one account must have no config_dir: the normal one, where Claude Code already runs"
    return out, ""


def load(cfg: dict) -> list:
    """[{"name", "config_dir": Path or None, "max_week": percent, if set}] in order of preference; [] when there are none or the list is invalid (see `problem`)."""
    return _read(cfg)[0]


def problem(cfg: dict) -> str:
    return _read(cfg)[1]


def env(account: "dict | None", base: Mapping) -> "dict | None":
    """The environment a `claude` command needs to run on an account. None: inherit it (no accounts configured)."""
    if account is None:
        return None
    out = {k: v for k, v in base.items() if k != "CLAUDE_CONFIG_DIR"}
    return {**out, "CLAUDE_CONFIG_DIR": str(account["config_dir"])} if account["config_dir"] else out


def by_folder(accounts: list, folder) -> "dict | None":
    """The account a `CLAUDE_CONFIG_DIR` value belongs to (empty: the normal one), or None."""
    key = _key(folder) if folder else ""
    key = "" if key == _key(_default_folder()) else key
    return next((a for a in accounts if (_key(a["config_dir"]) if a["config_dir"] else "") == key), None)


_WINDOW_OF = {"session": "five_hour", "weekly": "seven_day"}
CLEARLY_FREE = 95                   # a percentage below this, read after a notice, says the limit is over


def _outdated(notice: dict, view: dict, now: datetime) -> bool:
    """Was this limit's window seen well below 100 % after the notice? Then it was reset early, or its time was read wrongly."""
    w = (view.get("windows") or {}).get(_WINDOW_OF.get(notice.get("kind"), ""))
    if not w or not notice.get("at") or view.get("age_s") is None:
        return False
    read_at = now - timedelta(seconds=view["age_s"])
    return w["percent"] < CLEARLY_FREE and read_at > datetime.fromisoformat(notice["at"]) + timedelta(seconds=60)


def blocked_until(view: dict, notices: list, now: datetime) -> "datetime | None":
    """Until when an account is at a limit: the latest of its full windows (`planusage.view`) and of its workers' limit notices."""
    until = [now + timedelta(seconds=w["resets_in_s"]) for w in (view.get("windows") or {}).values()
             if w and w["percent"] >= 100 and w.get("resets_in_s")]
    until += [datetime.fromisoformat(n["resume_at"]) for n in notices
              if n and n.get("resume_at") and not _outdated(n, view, now)]
    return max((u for u in until if u > now), default=None)


UNKNOWN_RESET = timedelta(hours=1)   # a reserve whose end is not known: until the numbers say otherwise


def reserved_until(account: dict, view: dict, now: datetime) -> "datetime | None":
    """Until when the rest of an account's week is kept for the user (its `max_week` was reached), or None."""
    w = (view.get("windows") or {}).get("seven_day")
    if not account.get("max_week") or not w or w.get("expired") or w["percent"] < account["max_week"]:
        return None
    return now + (timedelta(seconds=w["resets_in_s"]) if w.get("resets_in_s") else UNKNOWN_RESET)


def choose(accounts: list, blocked: Mapping, logged_out) -> "dict | None":
    """The first account that can work now, or None."""
    return next((a for a in accounts if a["name"] not in logged_out and not blocked.get(a["name"])), None)


def soonest(accounts: list, blocked: Mapping, logged_out) -> "dict | None":
    """When none can work: the logged-in one whose limit ends first (its worker waits there); all logged out: the first."""
    able = [a for a in accounts if a["name"] not in logged_out]
    return min(able, key=lambda a: blocked.get(a["name"]) or datetime.min) if able else (accounts[0] if accounts else None)
