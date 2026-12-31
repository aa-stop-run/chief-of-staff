"""A command a project declares in projects.json (`install`, `tests`): read and validated in one place. It is only ever read from
that file, never received from the dashboard."""
from __future__ import annotations

import os
import shlex

NO_OBJECT = "expected an object with «command»"


def invalid(key: str, why: str) -> str:
    return f"the {key} entry of this project in projects.json is invalid: {why}"


def argv_of(cmd, field: str = "command") -> tuple[list, str]:
    """(argv, '') of a command written as a string or as a list, or ([], reason). `field` is what the reason calls it."""
    if isinstance(cmd, str) and cmd.strip():
        try:
            return shlex.split(cmd, posix=os.name != "nt"), ""      # Windows: keep the backslashes of C:\tools\deploy.bat
        except ValueError as e:
            return [], str(e) if field == "command" else f"«{field}»: {e}"
    if isinstance(cmd, list) and cmd and all(isinstance(x, str) and x for x in cmd):
        return list(cmd), ""
    return [], f"«{field}» must be a non-empty string or list of strings"


def is_seconds(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def entry_for(cfg: dict, key: str, name: str, default_timeout: int, max_timeout: int) -> tuple[dict, str]:
    """({command: argv, timeout}, ''), ({}, '') when the project has no entry under `key`, or ({}, reason) when it is invalid."""
    section = (cfg or {}).get(key)
    raw = section.get(name) if isinstance(section, dict) else None
    if raw is None or raw == {}:
        return {}, ""
    if not isinstance(raw, dict):
        return {}, invalid(key, NO_OBJECT)
    argv, why = argv_of(raw.get("command"))
    if why:
        return {}, invalid(key, why)
    timeout = raw.get("timeout", default_timeout)
    if not is_seconds(timeout, 10, max_timeout):
        return {}, invalid(key, f"«timeout» must be a number of seconds from 10 to {max_timeout}")
    return {"command": argv, "timeout": timeout}, ""
