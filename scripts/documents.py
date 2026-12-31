"""The documents generated from a project (its code analysis and its diagrams), kept in the Chief's home and never in the repo:

    state/documents/<folder>-<8 hex>/code-analysis/<id>.json            what it is: commit, branch, files, the page's name
                                                   <id>-<random>.html   the page
                                                   <id>.run.json        the run in progress, or why the last one gave nothing
                                     diagrams/<id>.json, <id>-<random>.html          the same, for a diagram the user accepted
    state/documents/<folder>-<8 hex>/work/<run>/                        the throw-away copy of the commit

Only the last version is kept. Whether it still holds is worked out when it is read (`freshness`), never stored. `Tickets` are what
opens a page: random, short-lived and good for one document, so the dashboard's token is never in an address."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path, PurePosixPath

import atomicio
from combine import CombineError, _git, _must
from combine import remove as drop_worktree
from junction import Junctions

ANALYSIS_DIR = "code-analysis"          # left out of the backups (home.backup): it costs nothing to make again
DIAGRAMS_DIR = "diagrams"               # kept in the backups: a diagram costs money
MAX_SUBJECT = 120
SUBJECT_LONG = "the subject is too long (max. {0} characters)"
SUBJECT_INVALID = "invalid subject"
WORK_DIR = "work"
TTL_S = 300
_ID = re.compile(r"[0-9a-f]{16}")
_key = Junctions._key                   # the folder as the system compares it: on Linux `Repo` and `repo` are two


def _sha(text: str, n: int) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:n]


def folder_key(path) -> str:
    """The project's folder here: from its path, so renaming the project loses nothing."""
    key = _key(path)
    return f"{re.sub(r'[^A-Za-z0-9._-]+', '-', Path(key).name)[:40]}-{_sha(key, 8)}"


def doc_id(path, kind: str, subject: str, lang: str, folder: str) -> str:
    """One document of one project: unique in the whole Chief."""
    return _sha(json.dumps([_key(path), kind, subject, lang, folder]), 16)


def folder_of(kind: str) -> str:
    return ANALYSIS_DIR if kind == "analysis" else DIAGRAMS_DIR


def clean_subject(text) -> str:
    """What the diagram is about, on one line; "" is the whole project."""
    if text is None:
        return ""
    if not isinstance(text, str):
        raise ValueError(SUBJECT_INVALID)
    out = " ".join(text.split())
    if len(out) > MAX_SUBJECT:
        raise ValueError(SUBJECT_LONG.format(MAX_SUBJECT))
    return out


def subject_key(text: str) -> str:
    """Two subjects with the same key are the same diagram."""
    return clean_subject(text).casefold()


def take_out(work: Path, secret_paths) -> list:
    """Remove from a copy the files named like secrets and every symbolic link (it could lead out of the repo)."""
    names, links = [], []
    for at, dirs, files in os.walk(work):               # what is really there: git's names may not be readable as text
        if Path(at) == work:
            dirs[:] = [d for d in dirs if d != ".git"]
        here = [(Path(at) / n).relative_to(work).as_posix() for n in [*dirs, *files]]
        names += here
        links += [n for n in here if (work / n).is_symlink()]
    out = sorted({*links, *(n for n in secret_paths(names) if not (work / n).is_dir())})
    for n in out:
        (work / n).unlink()
    return [os.fsencode(n).decode("utf-8", "replace") for n in out]


def make_source(repo, commit: str, dest, secret_paths) -> None:
    """The copy of `commit` a diagram is drawn from: a git worktree of its own, without secrets. Made again when it exists."""
    dest = Path(dest)
    if dest.exists():
        drop_worktree(str(repo), str(dest))
    _must(repo, "worktree", "prune")                    # one deleted by hand is still registered, and git would refuse its folder
    dest.parent.mkdir(parents=True, exist_ok=True)
    _must(repo, "worktree", "add", "--detach", str(dest), commit)
    try:
        take_out(dest, secret_paths)
    except OSError:
        drop_worktree(str(repo), str(dest))
        raise


def count_cited(names, cited) -> int:
    """How many of these files are one of the cited paths, or inside a cited folder."""
    known = set(cited)
    if known & {"", "."}:                               # the whole project
        return len(names)
    return sum(1 for name in names if name in known or any(str(p) in known for p in PurePosixPath(name).parents))


def freshness(repo, record: dict) -> dict:
    """Does the document still describe the project? `same`, `changed` (that many of its files) or `gone` (its commit cannot be
    compared any more), and how many commits have passed. A new file changes nothing here: the commits passed hint at it."""
    try:
        commit = record["commit"]
        diff = _git(repo, "diff", "--name-only", "--no-renames", "-z", f"{commit}..HEAD")
        count = _git(repo, "rev-list", "--count", f"{commit}..HEAD")
        if diff.returncode == 0 and count.returncode == 0:
            cited = [f.rstrip("/") for f in record["files"]]
            n = count_cited(set(diff.stdout.split("\0")) - {""}, cited)
            return {"state": "changed" if n else "same", "changed": n, "passed": int(count.stdout)}
    except CombineError:
        pass
    return {"state": "gone", "changed": 0, "passed": 0}


class Store:
    def __init__(self, state):
        self.root = Path(state) / "documents"
        self._lock = threading.Lock()

    def folder(self, path, kind: str = "analysis") -> Path:
        return self.root / folder_key(path) / folder_of(kind)

    def _folders(self, path) -> tuple:
        return tuple(self.root / folder_key(path) / name for name in (DIAGRAMS_DIR, ANALYSIS_DIR))

    def _find(self, path, id) -> tuple:
        """(folder, entry) of a document, or (None, None)."""
        if isinstance(id, str) and _ID.fullmatch(id):
            for d in self._folders(path):
                entry = self._entry(d, id)
                if entry:
                    return d, entry
        return None, None

    def work(self, path, run: str) -> Path:
        return self.root / folder_key(path) / WORK_DIR / run

    @staticmethod
    def _read(file: Path) -> "dict | None":
        try:
            got = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return got if isinstance(got, dict) else None

    def _entry(self, d: Path, id: str) -> "dict | None":
        doc, run = self._read(d / f"{id}.json"), self._read(d / f"{id}.run.json")
        if doc is None and run is None:
            return None
        base = doc if doc is not None else {"kind": "analysis", "subject": "", "lang": run.get("lang", ""), "folder": run.get("folder", "")}
        return {**base, "id": id, **({"run": run} if run else {})}

    def list(self, path) -> list:
        """The project's documents, and the runs that have no document yet, in a fixed order: the diagrams first."""
        rows = []
        for d in self._folders(path):
            ids = {f.name.split(".")[0] for f in d.glob("*.json")} if d.is_dir() else set()
            rows += [e for e in (self._entry(d, i) for i in ids if _ID.fullmatch(i)) if e]
        return sorted(rows, key=lambda r: (r["kind"] == "analysis", "" if r["kind"] == "analysis" else r["kind"], subject_key(r["subject"]), r["lang"], r["folder"], r["id"]))

    def get(self, path, id) -> "dict | None":
        return self._find(path, id)[1]

    def html(self, path, id) -> "Path | None":
        """The document's page, if it exists."""
        d, entry = self._find(path, id)
        name = (entry or {}).get("html")
        if not name or Path(name).name != name:
            return None
        file = d / name
        return file if file.is_file() else None

    def remove(self, path, id) -> bool:
        """Erase a document: its record first, so that a half-done removal is a document that no longer exists."""
        d, entry = self._find(path, id)
        if not entry:
            return False
        with self._lock:
            for file in (d / f"{id}.json", d / f"{id}.run.json", *d.glob(f"{id}-*.html")):
                file.unlink(missing_ok=True)
        return True

    def note_costs(self, costs: dict) -> None:
        """Keep in each diagram the last cost known of the request that drew it ({request: {cost_usd, unpriced}}): the ledger of the
        costs is shorter-lived than the diagram."""
        with self._lock:
            for file in self.root.glob(f"*/{DIAGRAMS_DIR}/*.json"):
                rec = self._read(file)
                known = costs.get((rec or {}).get("request") or "")
                if not known or not (known.get("cost_usd") or known.get("unpriced")):       # nothing measured, which is not «free»
                    continue
                new = {**rec, "cost": known["cost_usd"], "unpriced": bool(known.get("unpriced"))}
                if new != rec:
                    atomicio.write_text(file, json.dumps(new, ensure_ascii=False))

    def save(self, path, record: dict, html) -> dict:
        """Keep a new version. Writing its JSON is the moment the document changes; until then the previous one is untouched."""
        d, id = self.folder(path, record["kind"]), record["id"]
        with self._lock:
            d.mkdir(parents=True, exist_ok=True)
            page = d / f"{id}-{secrets.token_hex(4)}.html"
            rec = {**record, "html": page.name}
            try:
                shutil.copyfile(html, page)
                atomicio.write_text(d / f"{id}.json", json.dumps(rec, ensure_ascii=False))
            except BaseException:
                page.unlink(missing_ok=True)
                raise
            for old in d.glob(f"{id}-*.html"):
                if old != page:
                    try:
                        old.unlink()
                    except OSError:                 # being read right now (Windows): the next version removes it
                        pass
        return rec

    def set_run(self, path, id: str, run: "dict | None") -> None:
        """What is happening to the document (None: nothing, the last run ended well)."""
        file = self.folder(path) / f"{id}.run.json"
        with self._lock:
            if run is None:
                file.unlink(missing_ok=True)
            else:
                atomicio.write_text(file, json.dumps({**run, "id": id}, ensure_ascii=False))

    def runs(self) -> list:
        """Every stored run of every project, for the recovery at start-up."""
        return [r for r in (self._read(f) for f in sorted(self.root.glob(f"*/{ANALYSIS_DIR}/*.run.json"))) if r and r.get("id") and r.get("path")]


class Tickets:
    """In memory: a restart ends them all, and the page asks for another each time it opens a document."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock, self._live = clock, threading.Lock(), {}

    def issue(self, path, id: str, file=None) -> str:
        """`file`: a page of its own that this ticket opens, instead of the document's (a diagram not accepted yet)."""
        ticket, now = secrets.token_urlsafe(32), self._clock()
        with self._lock:
            self._live = {t: v for t, v in self._live.items() if v[2] > now}
            self._live[ticket] = (id, str(path), now + TTL_S, file)
        return ticket

    def lookup(self, id: str, ticket: str) -> "tuple | None":
        """(the project's folder, the ticket's own file or None), when the ticket is for this document and still valid."""
        with self._lock:
            got = self._live.get(ticket)
        return (got[1], got[3]) if got and got[0] == id and self._clock() < got[2] else None

    def resolve(self, id: str, ticket: str) -> "str | None":
        """The project's folder, when the ticket is for this document and still valid."""
        got = self.lookup(id, ticket)
        return got[0] if got else None
