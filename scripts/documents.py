"""The documents generated from a project (for now its code analysis), kept in the Chief's home and never in the repo:

    state/documents/<folder>-<8 hex>/code-analysis/<id>.json            what it is: commit, branch, files, the page's name
                                                   <id>-<random>.html   the page
                                                   <id>.run.json        the run in progress, or why the last one gave nothing
    state/documents/<folder>-<8 hex>/work/<run>/                        the throw-away copy of the commit

Only the last version is kept. Whether it still holds is worked out when it is read (`freshness`), never stored. `Tickets` are what
opens a page: random, short-lived and good for one document, so the dashboard's token is never in an address."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

import atomicio
from combine import CombineError, _git
from junction import Junctions

ANALYSIS_DIR = "code-analysis"          # left out of the backups (home.backup): it costs nothing to make again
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


def freshness(repo, record: dict) -> dict:
    """Does the document still describe the project? `same`, `changed` (that many of its files) or `gone` (its commit cannot be
    compared any more), and how many commits have passed. A new file changes nothing here: the commits passed hint at it."""
    try:
        commit = record["commit"]
        diff = _git(repo, "diff", "--name-only", "--no-renames", "-z", f"{commit}..HEAD")
        count = _git(repo, "rev-list", "--count", f"{commit}..HEAD")
        if diff.returncode == 0 and count.returncode == 0:
            n = len(set(diff.stdout.split("\0")) & set(record["files"]))
            return {"state": "changed" if n else "same", "changed": n, "passed": int(count.stdout)}
    except CombineError:
        pass
    return {"state": "gone", "changed": 0, "passed": 0}


class Store:
    def __init__(self, state):
        self.root = Path(state) / "documents"
        self._lock = threading.Lock()

    def folder(self, path) -> Path:
        return self.root / folder_key(path) / ANALYSIS_DIR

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
        """The project's documents, and the runs that have no document yet, in a fixed order."""
        d = self.folder(path)
        ids = {f.name.split(".")[0] for f in d.glob("*.json")} if d.is_dir() else set()
        rows = [e for e in (self._entry(d, i) for i in ids if _ID.fullmatch(i)) if e]
        return sorted(rows, key=lambda r: (r["lang"], r["folder"], r["id"]))

    def get(self, path, id) -> "dict | None":
        return self._entry(self.folder(path), id) if isinstance(id, str) and _ID.fullmatch(id) else None

    def html(self, path, id) -> "Path | None":
        """The document's page, if it exists."""
        name = (self.get(path, id) or {}).get("html")
        if not name or Path(name).name != name:
            return None
        file = self.folder(path) / name
        return file if file.is_file() else None

    def save(self, path, record: dict, html) -> dict:
        """Keep a new version. Writing its JSON is the moment the document changes; until then the previous one is untouched."""
        d, id = self.folder(path), record["id"]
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

    def issue(self, path, id: str) -> str:
        ticket, now = secrets.token_urlsafe(32), self._clock()
        with self._lock:
            self._live = {t: v for t, v in self._live.items() if v[2] > now}
            self._live[ticket] = (id, str(path), now + TTL_S)
        return ticket

    def resolve(self, id: str, ticket: str) -> "str | None":
        """The project's folder, when the ticket is for this document and still valid."""
        with self._lock:
            got = self._live.get(ticket)
        return got[1] if got and got[0] == id and self._clock() < got[2] else None
