"""Make a project's code analysis with Archify, without AI: on a throw-away copy of the last commit, in the background.

Run by the server, one at a time in the whole Chief; the others wait their turn. The project's checkout and branches are never
touched. Files named like secrets and symbolic links are taken out of the copy first. The new document replaces the previous one
only when everything went well; else the run keeps the reason. `recover` settles, at start-up, what a previous server left half-way."""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

import archify
import combine
import documents
import procs
from projectview import redact

TIMEOUT_S = 300
KILL_AFTER_S = 5.0
LIVE = ("waiting", "running")
PRIVATE = ("owner", "owner_start", "pid", "pid_start", "tmp", "work", "path")          # only for `recover`: never on the page

BUSY = "this analysis is already being made"
INTERRUPTED = "Interrupted: the Chief restarted"
LIMIT = "Stopped after {0} s"
NO_PAGE = "Archify ended without writing the page"
NO_FILES = "No file of this language was found in that folder"
NO_FOLDER = "The folder is not in the last commit"
INTERNAL = "internal error (see the server console)"
MESSAGES = (BUSY, INTERRUPTED, LIMIT, NO_PAGE, NO_FILES, NO_FOLDER, INTERNAL)


class _Failed(Exception):
    """The run gives no document; the message is for the user."""


class _Job:
    def __init__(self, path: str, lang: str, folder: str):
        self.path, self.lang, self.folder = str(path), lang, folder
        self.id = documents.doc_id(path, "analysis", "", lang, folder)
        self.stop, self.done = threading.Event(), threading.Event()
        self.rec = {"state": "waiting", "reason": "", "lang": lang, "folder": folder, "path": self.path, "at": time.time(),
                    "owner": os.getpid(), "owner_start": procs.process_start(os.getpid()) or ""}


class Runs:
    def __init__(self, home, store, secret_paths, archify=archify, spawn=threading.Thread):
        self.home, self.store = Path(home), store
        self._secret_paths, self._archify, self._spawn = secret_paths, archify, spawn
        self._lock = threading.Lock()
        self._jobs: dict = {}               # document id -> _Job, waiting or running (the id already says which project)
        self._queue: deque = deque()
        self._working = False
        self._last: dict = {}               # document id -> its last _Job (the tests wait on it)

    # ---- from the server's routes ----
    def start(self, path, lang: str, folder: str) -> str:
        job = _Job(path, lang, folder)
        with self._lock:
            stored = (self.store.get(path, job.id) or {}).get("run") or {}
            if job.id in self._jobs or (stored.get("state") in LIVE and procs.owner_alive(stored)):       # by us, or by a second Chief on this home
                raise ValueError(BUSY)
            self.store.set_run(path, job.id, job.rec)
            self._jobs[job.id] = self._last[job.id] = job
            self._queue.append(job)
            idle, self._working = not self._working, True
        if idle:
            try:
                self._spawn(target=self._loop, daemon=True).start()
            except Exception:  # noqa: BLE001 - no thread: nothing may stay busy for ever
                traceback.print_exc(file=sys.stderr)
                with self._lock:
                    left, self._working = list(self._queue), False
                    self._queue.clear()
                for j in left:
                    self._end(j, "failed", INTERNAL)
        return job.id

    def cancel(self, path, id) -> bool:
        """Stop a run of this project. One that waits leaves the queue; one that runs is ended by its thread shortly after."""
        with self._lock:
            job = self._jobs.get(id) if isinstance(id, str) else None
            if job is None or job.id != documents.doc_id(path, "analysis", "", job.lang, job.folder):
                return False
            job.stop.set()
            waiting = job in self._queue
            if waiting:
                self._queue.remove(job)
        if waiting:
            self._end(job, "cancelled", "")
        return True

    def wait(self, id: str, timeout: float) -> bool:
        with self._lock:
            job = self._last.get(id)
        return job.done.wait(timeout) if job else True

    def recover(self) -> None:
        """At start-up: end and clean what a server that is gone left half-way. A second Chief that is alive is left alone."""
        for rec in self.store.runs():
            with self._lock:
                ours = rec["id"] in self._jobs
            if ours or rec.get("state") not in LIVE or procs.owner_alive(rec):
                continue
            try:
                procs.end_left(rec, KILL_AFTER_S)
                self._remove_copy(rec["path"], rec.get("work"))
                self._archify.remove_tmp(rec.get("tmp"))
                self._store_end(rec["path"], rec["id"], rec, "interrupted", INTERRUPTED)
            except Exception:  # noqa: BLE001 - the others must still be settled
                traceback.print_exc(file=sys.stderr)

    # ---- the thread ----
    def _loop(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._working = False
                    return
                job = self._queue.popleft()
            state, reason = "", ""
            try:
                self._make(job)
            except (_Failed, archify.ArchifyError) as e:
                state, reason = "failed", str(e)
            except combine.CombineError as e:
                state, reason = "failed", self._words(job, str(e))
            except Exception:  # noqa: BLE001 - the next in line must still run
                traceback.print_exc(file=sys.stderr)
                state, reason = "failed", INTERNAL
            if state and job.stop.is_set():
                state, reason = "cancelled", ""
            self._end(job, state, reason)

    def _end(self, job: _Job, state: str, reason: str) -> None:
        """Forget the run (`state` empty: it gave its document) and let the document be asked for again."""
        try:
            if state:
                self._store_end(job.path, job.id, job.rec, state, reason)
            else:
                self.store.set_run(job.path, job.id, None)
        except OSError:
            traceback.print_exc(file=sys.stderr)
        with self._lock:
            self._jobs.pop(job.id, None)
        job.done.set()

    def _store_end(self, path, id: str, rec: dict, state: str, reason: str) -> None:
        kept = {k: v for k, v in rec.items() if k not in PRIVATE or k == "path"}
        self.store.set_run(path, id, {**kept, "state": state, "reason": reason, "at": time.time()})

    def _note(self, job: _Job, **more) -> None:
        job.rec = {**job.rec, **more}
        self.store.set_run(job.path, job.id, job.rec)

    @staticmethod
    def _words(job: _Job, text: str) -> str:
        """An error of git or Archify for the page: without the temporary folders and without secrets, short."""
        for at in (job.rec.get("work"), job.rec.get("tmp")):
            text = text.replace(at, Path(job.path).name) if at else text
        return redact(text.strip())[:300]

    def _make(self, job: _Job) -> None:
        tmp = self._archify.make_tmp()
        work = self.store.work(job.path, secrets.token_hex(4)) / Path(job.path).name           # Archify names the page after its folder
        try:
            self._note(job, state="running", tmp=str(tmp), work=str(work))                     # before anything exists: `recover` must know
            work.parent.mkdir(parents=True, exist_ok=True)
            record = self._analyse(job, tmp, work)
            if job.stop.is_set():
                raise _Failed("")
            page = tmp / "out" / "analysis" / "repo.analysis.html"
            self._hide_folders(page, Path(job.path).name, work, tmp, self._archify.folder(self.home))
            self.store.save(job.path, record, page)
        finally:
            self._remove_copy(job.path, str(work))
            self._archify.remove_tmp(tmp)

    @staticmethod
    def _hide_folders(page: Path, name: str, *folders) -> None:
        """Archify writes its own command line in the page: put the project's name where the Chief's folders are."""
        text = page.read_bytes()
        for at in map(str, folders):
            for spelled in (json.dumps(at, ensure_ascii=False)[1:-1], at):          # inside JSON a Windows path has its bars doubled
                text = text.replace(os.fsencode(spelled), os.fsencode(name))
        page.write_bytes(text)

    def _analyse(self, job: _Job, tmp: Path, work: Path) -> dict:
        commit = combine.run(job.path, [], str(work))["head"]
        branch = combine._git(job.path, "branch", "--show-current").stdout.strip()
        removed = self._take_out(work)
        root = work / job.folder
        if not root.is_dir():
            raise _Failed(NO_FOLDER)
        got = self._archify.run(self.home, ["code-analysis", "prepare", str(root), "--out", str(tmp / "out"), "--language", job.lang], cwd=tmp, tmp=tmp,
                                timeout=TIMEOUT_S, stop=job.stop,
                                on_start=lambda pid: self._note(job, pid=pid, pid_start=procs.process_start(pid) or ""))
        if got["why"] or got["rc"] != 0:
            raise _Failed(LIMIT.format(TIMEOUT_S) if got["why"] == "timeout" else self._reason(job, got["output"]))
        return {"id": job.id, "kind": "analysis", "subject": "", "lang": job.lang, "folder": job.folder, "commit": commit, "branch": branch,
                "at": time.time(), "cost": 0, **self._facts(job, tmp / "out" / "analysis"), "removed": removed, "path": job.path}

    def _take_out(self, work: Path) -> list:
        """Remove from the copy the files named like secrets and every symbolic link (it could lead out of the repo)."""
        names, links = [], []
        for at, dirs, files in os.walk(work):               # what is really there: git's names may not be readable as text
            if Path(at) == work:
                dirs[:] = [d for d in dirs if d != ".git"]
            here = [(Path(at) / n).relative_to(work).as_posix() for n in [*dirs, *files]]
            names += here
            links += [n for n in here if (work / n).is_symlink()]
        out = sorted({*links, *(n for n in self._secret_paths(names) if not (work / n).is_dir())})
        for n in out:
            (work / n).unlink()
        return [os.fsencode(n).decode("utf-8", "replace") for n in out]

    @staticmethod
    def _facts(job: _Job, analysis: Path) -> dict:
        """The files the analysis is about, from the root of the repo, and whether none of their imports was linked to another of them
        (`unlinked`): the project's own code then shows as external, most likely because the folder is not where its imports start."""
        try:
            facts = json.loads((analysis / "raw-facts.json").read_text(encoding="utf-8"))
            names = [f["path"] for f in facts["files"]]
            linked = [bool(i["resolved"]) for i in facts.get("imports", [])]
            if not (analysis / "repo.analysis.html").stat().st_size:
                raise _Failed(NO_PAGE)
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise _Failed(NO_PAGE) from e
        if not names:
            raise _Failed(NO_FILES)
        return {"files": [f"{job.folder}/{n}" if job.folder else n for n in names], "unlinked": len(names) > 1 and bool(linked) and not any(linked)}

    def _reason(self, job: _Job, output: str) -> str:
        try:
            said = str(archify.last_json(output)["diagnostics"][0]["message"])
        except (KeyError, IndexError, TypeError):
            said = next((ln for ln in reversed(output.splitlines()) if ln.strip()), "") or NO_PAGE
        return self._words(job, said)

    def _remove_copy(self, path, work) -> None:
        """Remove the copy of the commit, only if it is where this module makes them: state/documents/<project>/work/<run>/<name>."""
        at = Path(os.path.abspath(work)) if work else None
        if not at or at.parent.parent != self.store.work(path, "any").parent.absolute():
            return
        combine.remove(str(path), str(at))
        try:
            at.parent.rmdir()
        except OSError:
            pass
