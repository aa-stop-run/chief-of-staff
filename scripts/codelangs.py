"""Which code analyses a repo is offered: a language with 10 % or more of its code files, and the deepest folder that holds them all
(for Python never inside a package: its imports start at the folder above).
Read from the last commit (never from the folder, which may hold secrets and uncommitted work)."""
from __future__ import annotations

import posixpath

from combine import CombineError, _git

# what Archify analyses with Node alone; Go, Rust and C/C++ need an SDK, the network or a build description
LANGS = {"py": (".py",), "ts": (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "java": (".java",), "kotlin": (".kt", ".kts")}
OTHER = (".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp", ".dart", ".cs", ".rb", ".php", ".swift", ".cbl", ".cob")     # only count in the total
SHARE = 0.10
VENDORED = {"node_modules", ".venv", "venv", "site-packages"}
_BY_EXT = {ext: lang for lang, exts in LANGS.items() for ext in exts}

BAD_LANG = "that language cannot be analysed here: choose one from the list"
BAD_FOLDER = "that folder is not in the last commit"
MESSAGES = (BAD_LANG, BAD_FOLDER)


def tree(repo) -> tuple:
    """(files, folders) of the last commit; symbolic links and submodules are neither. Empty without commits."""
    try:
        r = _git(repo, "ls-tree", "-r", "-t", "-z", "HEAD")
    except CombineError:
        return [], set()
    files, folders = [], set()
    for row in r.stdout.split("\0") if r.returncode == 0 else ():
        head, _, name = row.partition("\t")
        mode = head.split(" ")[0]
        if mode == "040000":
            folders.add(name)
        elif mode.startswith("100"):
            files.append(name)
    return files, folders


def _by_language(files) -> tuple:
    by, total = {}, 0
    for f in files:
        ext = posixpath.splitext(f)[1].lower()
        if VENDORED & set(f.split("/")[:-1]) or not (ext in _BY_EXT or ext in OTHER):
            continue
        total += 1
        if ext in _BY_EXT:
            by.setdefault(_BY_EXT[ext], []).append(f)
    return by, total


def supported(files) -> bool:
    """Is there anything here that can be analysed?"""
    return bool(_by_language(files)[0])


def _root(lang: str, names, files: set) -> str:
    """The deepest folder that holds the files of a language."""
    folder = posixpath.commonpath([posixpath.dirname(n) for n in names])
    while lang == "py" and folder and f"{folder}/__init__.py" in files:          # `from app.b import …` is found from the folder that holds `app`
        folder = posixpath.dirname(folder)
    return folder


def propose(files) -> list:
    """[{lang, folder, files}], the language with most files first."""
    by, total = _by_language(files)
    present = set(files)
    rows = [{"lang": lang, "folder": _root(lang, names, present), "files": len(names)}
            for lang, names in by.items() if len(names) >= SHARE * total]
    return sorted(rows, key=lambda r: (-r["files"], r["lang"]))


def check(lang, folder, folders) -> str:
    """Why this analysis cannot be asked for, or "". The folder must be written exactly as the commit has it, so `..`, an absolute
    path and a symbolic link are refused by not being there."""
    if not isinstance(lang, str) or lang not in LANGS:
        return BAD_LANG
    return "" if folder == "" or (isinstance(folder, str) and folder in folders) else BAD_FOLDER
