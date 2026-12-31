"""Share one Claude Code configuration between accounts: links from an account's folder to the first one's (settings, CLAUDE.md, rules,
skills, projects…). What belongs to the account itself is never linked: its login, its `.claude.json` and its background sessions.
Nothing that is already there is replaced."""
import os
from pathlib import Path

SHARED = ("settings.json", "settings.local.json", "CLAUDE.md", "AGENTS.md", "rules", "skills", "agents", "commands", "hooks", "scripts",
          "plugins", "projects")


def _is_link_to(there: Path, source: Path) -> bool:
    try:
        return there.exists() and os.path.samefile(there, source)
    except OSError:
        return False


def _make(there: Path, source: Path) -> bool:
    try:
        there.symlink_to(source, target_is_directory=source.is_dir())
        return True
    except OSError:
        if os.name != "nt" or not source.is_dir():
            return False
    try:                                                       # Windows without the permission for symbolic links: a junction needs none
        import _winapi
        _winapi.CreateJunction(str(source), str(there))
        return True
    except (ImportError, OSError):
        return False


def missing(src: Path, dst: Path) -> list:
    """What the first account has and the other does not share."""
    return [n for n in SHARED if (src / n).exists() and not _is_link_to(dst / n, src / n)]


def link(src: Path, dst: Path) -> dict:
    """{linked, already, kept (something else is there), failed (this machine does not allow the link)}: names in each."""
    out = {"linked": [], "already": [], "kept": [], "failed": []}
    dst.mkdir(parents=True, exist_ok=True)
    for name in SHARED:
        source, there = (src / name).resolve(), dst / name
        if not source.exists():
            continue
        kind = "already" if _is_link_to(there, source) else "kept" if os.path.lexists(there) else "linked" if _make(there, source) else "failed"
        out[kind].append(name)
    return out
