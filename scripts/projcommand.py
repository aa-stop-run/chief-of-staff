"""A command a project declares in projects.json (`install`, `tests`): read and validated in one place. It is only ever read from
that file, never received from the dashboard."""
from __future__ import annotations

import os
import shlex

NO_OBJECT = "expected an object with «command»"


def invalid(key: str, why: str) -> str:
    return f"the {key} entry of this project in projects.json is invalid: {why}"


def entry_for(cfg: dict, key: str, name: str, default_timeout: int, max_timeout: int) -> tuple[dict, str]:
    """({command: argv, timeout}, ''), ({}, '') when the project has no entry under `key`, or ({}, reason) when it is invalid."""
    section = (cfg or {}).get(key)
    raw = section.get(name) if isinstance(section, dict) else None
    if raw is None or raw == {}:
        return {}, ""
    if not isinstance(raw, dict):
        return {}, invalid(key, NO_OBJECT)
    cmd = raw.get("command")
    if isinstance(cmd, str) and cmd.strip():
        try:
            argv = shlex.split(cmd, posix=os.name != "nt")      # Windows: keep the backslashes of C:\tools\deploy.bat
        except ValueError as e:
            return {}, invalid(key, str(e))
    elif isinstance(cmd, list) and cmd and all(isinstance(x, str) and x for x in cmd):
        argv = list(cmd)
    else:
        return {}, invalid(key, "«command» must be a non-empty string or list of strings")
    timeout = raw.get("timeout", default_timeout)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 10 <= timeout <= max_timeout:
        return {}, invalid(key, f"«timeout» must be a number of seconds from 10 to {max_timeout}")
    return {"command": argv, "timeout": timeout}, ""
