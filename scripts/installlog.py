"""What the Chief remembers of installs, per project folder, in `state/installs.json`: the last install, so a restart never shows an
older result as the current one, and which commits worked, so a failed verification can say what to go back to.

Only the server writes it, so after the first read the memory is the truth. It is an extra: a file that cannot be read or written
never raises and never stops an install or an integration; `problem` says it and the page shows it."""
from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path

import atomicio

KEEP = 10                       # commits kept per folder, plus the best one to go back to
INSTALLED, VERIFIED, FAILED, BEFORE = "installed", "verified", "failed", "before"


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _is_last(x) -> bool:
    return (isinstance(x, dict) and isinstance(x.get("state"), str) and _is_number(x.get("started")) and _is_number(x.get("at"))
            and isinstance(x.get("commit", ""), str))


def _is_commit(x) -> bool:
    return (isinstance(x, dict) and isinstance(x.get("commit"), str) and x.get("state") in (INSTALLED, VERIFIED, FAILED)
            and _is_number(x.get("at")))


def _is_before(x) -> bool:
    return isinstance(x, dict) and isinstance(x.get("commit"), str) and _is_number(x.get("at"))


def _is_folder(x) -> bool:
    return (isinstance(x, dict) and ("last" not in x or _is_last(x["last"])) and ("before" not in x or _is_before(x["before"]))
            and isinstance(x.get("commits", []), list) and all(_is_commit(c) for c in x.get("commits", [])))


def _parse(text: str) -> dict | None:
    """The folders of the file, or None when it is not one of ours."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    folders = data.get("folders") if isinstance(data, dict) else None
    return folders if isinstance(folders, dict) and all(_is_folder(x) for x in folders.values()) else None


def _ranked(folder: dict, current: str) -> list:
    """The commits one could go back to from `current`, best first: verified by the project's own `verify`, then by the default
    verification, then installed, the most recent first; then the one before the first merge. Never `current` nor one whose
    verification failed."""
    newest = list(reversed(folder.get("commits", [])))
    own = [c for c in newest if c["state"] == VERIFIED and not c.get("default")]
    default = [c for c in newest if c["state"] == VERIFIED and c.get("default")]
    known = own + default + [c for c in newest if c["state"] == INSTALLED]
    before = [{**folder["before"], "state": BEFORE}] if "before" in folder else []
    return [c for c in known + before if c["commit"] != current]


def _trimmed(commits: list) -> list:
    """The most recent KEEP commits (the list is in order of use) and the best one to go back to, however old it is."""
    kept = commits[-KEEP:]
    best = _ranked({"commits": commits}, commits[-1]["commit"])[:1]
    return [c for c in best if c not in kept] + kept


def _key(folder) -> str:
    return os.path.normcase(str(Path(folder)))


class InstallLog:
    def __init__(self, path=None, clock=time.time):
        self._path, self._clock = Path(path) if path else None, clock     # no path: only in memory
        self._lock = threading.Lock()
        self._folders: dict | None = None       # read on first use, never when the module is imported
        self._unwritable = False
        self._unreadable = False                # said until the Chief restarts, also after a write that worked
        self._broken = False                    # the file is there but is not ours: set aside by the first write
        self._keep_out = False                  # the file could not even be read: it may be fine, so it is never written over

    def _data(self) -> dict:
        if self._folders is None:
            self._folders = {}
            if self._path:
                self._read()
        return self._folders

    def _read(self) -> None:
        try:
            found = _parse(self._path.read_text(encoding="utf-8"))
            self._broken = found is None
            self._folders = found or {}
        except FileNotFoundError:
            pass
        except UnicodeDecodeError:
            self._broken = True
        except OSError:
            self._keep_out = True
        self._unreadable = self._broken or self._keep_out

    def _folder(self, folder) -> dict:
        return self._data().get(_key(folder), {})

    def _change(self, folder, **fields) -> None:
        """Replace fields of one folder and write the file. The caller holds the lock."""
        self._folders = {**self._data(), _key(folder): {**self._folder(folder), **fields}}
        if not self._path or self._keep_out:
            return
        try:
            if self._broken:
                os.replace(self._path, self._path.with_name(self._path.name + ".bad"))
                self._broken = False
            atomicio.write_text(self._path, json.dumps({"folders": self._folders}, ensure_ascii=False, indent=1))
            self._unwritable = False
        except OSError:
            self._unwritable = True

    def problem(self) -> str:
        """Why the history may be missing: "", "unreadable" or "unwritable" (until a write works)."""
        with self._lock:
            self._data()
            return "unreadable" if self._unreadable else "unwritable" if self._unwritable else ""

    def last(self, folder) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._folder(folder).get("last"))

    def set_last(self, folder, last: dict) -> None:
        with self._lock:
            self._change(folder, last=copy.deepcopy(last))

    def mark(self, folder, commit: str, state: str, default: bool = False) -> bool:
        """`commit` was installed, verified or failed its verification. «installed» never replaces what a verification said, and
        passing the default verification never replaces having passed the project's own. True when the commit was not known yet."""
        if not commit:
            return False
        with self._lock:
            commits = self._folder(folder).get("commits", [])
            old = next((c for c in commits if c["commit"] == commit), None)
            if old and state == INSTALLED and old["state"] != INSTALLED:
                return False
            new = {"commit": commit, "state": state, "at": self._clock(), **({"default": True} if default and state == VERIFIED else {})}
            if old and new.get("default") and old["state"] == VERIFIED and not old.get("default"):
                new = old                               # the own mark stays; only the commit is the most recently used
            self._change(folder, commits=_trimmed([c for c in commits if c is not old] + [new]))
            return old is None

    def forget(self, folder, commit: str) -> None:
        with self._lock:
            commits = self._folder(folder).get("commits", [])
            if any(c["commit"] == commit for c in commits):
                self._change(folder, commits=[c for c in commits if c["commit"] != commit])

    def note_before(self, folder, commit: str) -> None:
        """The HEAD before the Chief's first merge in a project it never installed: the only way back it can offer at first."""
        with self._lock:
            known = self._folder(folder)
            if commit and "before" not in known and not known.get("commits"):
                self._change(folder, before={"commit": commit, "at": self._clock()})

    def candidates(self, folder, current: str) -> list:
        with self._lock:
            return copy.deepcopy(_ranked(self._folder(folder), current))
