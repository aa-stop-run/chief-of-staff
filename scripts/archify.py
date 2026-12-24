"""The only way the Chief runs Archify (github.com/tt-a1i/archify), which draws a project's documents.

One version is allowed: the copy the user audited, pinned by the hash of its files. `install` copies it to
`<home>/tools/archify-<version>` and refuses any other content; `run` checks the hash again every time, accepts only the
subcommands listed here, turns its update check off and gives it a temporary folder of its own, short enough for Chrome."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import procs

VERSION = "3.4.0"
# of the audited copy: cd <folder> && find . -type f | LC_ALL=C sort | xargs -d '\n' sha256sum | sha256sum
TREE_HASH = "0f68e64eefdd3b89559f795157a1342b6a0f55a2f6c0478237d7a17bcc48ed1b"
SUBCOMMANDS = (("code-analysis", "prepare"),)
MAX_TMP = 66                    # with a longer TMPDIR Chrome's socket path does not fit and it does not start (measured on Linux)
TMP_PREFIX = "chief-ax-"
STEP_S = 0.2
READ_BYTES = 1 << 20
KILL_AFTER_S = 5.0
OUTPUT_BYTES = 64_000
ENTRY = "bin/archify.mjs"
# the same places, in the same order, as findChrome in docs/cdp.mjs
CHROME_PATHS = ("C:/Program Files/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser")

MISSING = "Archify is not installed: chief.py archify install <folder>"
CHANGED = "The installed Archify is not the pinned version: it does not run"
NO_NODE = "Node.js was not found"
TMP_LONG = "the temporary folder path is too long ({0} characters, at most 66)"
NOT_ARCHIFY = "that folder is not a copy of Archify (no bin/archify.mjs)"
OTHER_HASH = "that copy is not the audited Archify 3.4.0: a file was changed, added or removed"
ODD_FILE = "Archify's folder holds something that is not a plain file"
NOT_ALLOWED = "Archify command not allowed"
MESSAGES = (MISSING, CHANGED, NO_NODE, TMP_LONG, NOT_ARCHIFY, OTHER_HASH, ODD_FILE, NOT_ALLOWED)


class ArchifyError(Exception):
    pass


def folder(home) -> Path:
    return Path(home) / "tools" / f"archify-{VERSION}"


def _files(root: Path):
    """Every file below `root`. A link, a device or a name the hash could not hold is refused: the hash would not see it."""
    for at, dirs, names in os.walk(root):
        for n in [*dirs, *names]:
            p = Path(at) / n
            if p.is_symlink() or not (p.is_dir() or p.is_file()) or "\\" in n or "\n" in n:
                raise ArchifyError(ODD_FILE)
        yield from (Path(at) / n for n in names)


def _file_hash(file: Path) -> str:
    got = hashlib.sha256()                    # not hashlib.file_digest: Python 3.10 does not have it
    with open(file, "rb") as f:
        while block := f.read(READ_BYTES):
            got.update(block)
    return got.hexdigest()


def tree_hash(path) -> str:
    """The hash of a folder's files and names, the same the shell command above gives."""
    root = Path(path)
    rows = sorted(("./" + p.relative_to(root).as_posix()).encode("utf-8", "surrogateescape") for p in _files(root))
    total = hashlib.sha256()
    for rel in rows:
        total.update(_file_hash(root / os.fsdecode(rel[2:])).encode("ascii") + b"  " + rel + b"\n")
    return total.hexdigest()


def problem(home) -> str:
    """Why Archify cannot run here, or ""."""
    at = folder(home)
    if not (at / ENTRY).is_file():
        return MISSING
    try:
        if tree_hash(at) != TREE_HASH:
            return CHANGED
    except (ArchifyError, OSError):
        return CHANGED
    return "" if shutil.which("node") else NO_NODE


def install(home, source) -> Path:
    """Copy the audited folder into the home. It is the copy that is hashed; with any other content nothing stays installed."""
    at, source = folder(home), Path(source).expanduser()
    if problem(home) in ("", NO_NODE):
        return at
    if not (source / ENTRY).is_file():
        raise ArchifyError(NOT_ARCHIFY)
    at.parent.mkdir(parents=True, exist_ok=True)
    new = at.parent / f".archify-{secrets.token_hex(4)}"
    try:
        shutil.copytree(source, new, symlinks=True)
        if tree_hash(new) != TREE_HASH:
            raise ArchifyError(OTHER_HASH)
        if at.exists():
            shutil.rmtree(at)
        new.rename(at)
    except (OSError, shutil.Error) as e:
        raise ArchifyError(str(e)[:300]) from e
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return at


def make_tmp() -> Path:
    """A temporary folder for one run, private and with a short path."""
    d = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
    n = len(os.fsencode(d))
    if procs.LINUX and n > MAX_TMP:
        d.rmdir()
        raise ArchifyError(TMP_LONG.format(n))
    return d


def remove_tmp(path) -> bool:
    """Remove a folder made by `make_tmp`, and nothing else."""
    if not path:
        return False
    p = Path(path)
    if not p.name.startswith(TMP_PREFIX) or p.parent != Path(tempfile.gettempdir()) or p.is_symlink():
        return False
    shutil.rmtree(p, ignore_errors=True)
    return not p.exists()


def environ(tmp) -> dict:
    env = {k: v for k, v in procs.clean_env().items() if not k.upper().startswith("ARCHIFY_")}
    return {**env, "ARCHIFY_UPDATE_CHECK_DISABLED": "1", "ARCHIFY_INDEX_CACHE": str(Path(tmp) / "index"), "XDG_CACHE_HOME": str(Path(tmp) / "cache"),
            "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)}


def run(home, args: list, cwd, tmp, timeout: float, stop, on_start) -> dict:
    """Run one allowed subcommand: {rc, output, why}. `why`: "" (it ended by itself), "timeout" or "cancelled" (`stop` was set).
    `on_start(pid)` is called as soon as it runs. Nothing it started is left running."""
    if tuple(args[:2]) not in SUBCOMMANDS:
        raise ArchifyError(NOT_ALLOWED)
    why = problem(home)
    if why:
        raise ArchifyError(why)
    own = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)} \
        if os.name == "nt" else {"start_new_session": True}
    with open(Path(tmp) / "output.log", "w+b") as log:            # a file, not a pipe: a child left behind would keep a pipe open
        try:
            proc = subprocess.Popen([shutil.which("node"), str(folder(home) / ENTRY), *args], cwd=str(cwd), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, env=environ(tmp), **own)
        except OSError as e:
            raise ArchifyError(str(e)[:300]) from e
        try:
            on_start(proc.pid)
            why = _watch(proc, timeout, stop)
        finally:
            procs.kill_group(proc.pid, KILL_AFTER_S)
            rc = proc.wait()
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - OUTPUT_BYTES))
        return {"rc": rc, "output": log.read().decode("utf-8", "replace"), "why": why}


def _watch(proc, timeout: float, stop) -> str:
    end = time.monotonic() + timeout
    while proc.poll() is None:
        if stop.wait(STEP_S):
            return "cancelled"
        if time.monotonic() > end:
            return "timeout"
    return ""


def last_json(output: str) -> dict:
    """The last line of the output that is a JSON object (what a subcommand reports), or {}."""
    for line in reversed(output.splitlines()):
        if line.startswith("{"):
            try:
                got = json.loads(line)
            except ValueError:
                continue
            if isinstance(got, dict):
                return got
    return {}


def chrome() -> str:
    """The browser the diagrams (not the code analysis) need, or ""."""
    return next((p for p in (os.environ.get("CHROME_PATH"), *CHROME_PATHS) if p and Path(p).exists()), "")
