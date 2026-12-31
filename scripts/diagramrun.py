"""The server's own check of every diagram, in the background and one at a time in the whole machine: the same `finalize` and the same
rules the worker's command used (`diagramcheck.py`), on the file that will be kept. What passes is written in the request's folder as
`check/diagram.html`; what that means for the request is decided by `document_flow.py`.

The machine's turn is taken first and the request only then, so waiting for another diagram never counts as a try."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import traceback
from pathlib import Path

import archify
import diagramcheck
import document_flow
import documents
import procs
from combine import CombineError
from projectview import redact

TIMEOUT_S = 120
POLL_S = 1.0
KILL_AFTER_S = 5.0
WAIT_S = 3600                   # how long the thread waits for its turn before it ends; the next `poke` starts another

NO_COMMIT = "the commit of this diagram is no longer in the repository"
INTERNAL = "internal error (see the server console)"
MESSAGES = (NO_COMMIT, INTERNAL)


class Verifier:
    def __init__(self, home, flow, secret_paths, archify=archify, spawn=threading.Thread, timeout=TIMEOUT_S, poll_s=POLL_S):
        """`flow()`: the `Features`, which does not exist yet when this is made."""
        self.home, self._flow, self._secret_paths, self._archify, self._spawn = Path(home), flow, secret_paths, archify, spawn
        self._timeout, self._poll_s = timeout, poll_s
        self._lock = threading.Lock()                # never held while `flow` is called: the order is Features, then this
        self._working = False
        self._now = None                             # (request id, the event that stops its check)
        self._unsaved = None                         # what `document_end` is still to be told: the request could not be written

    # ---- from the server ----
    def poke(self) -> None:
        """From the ticker: start the thread when there is something to check and none is running."""
        if self._working or not self._settle() or not self._flow().documents_due():
            return
        with self._lock:
            if self._working:
                return
            self._working = True
        try:
            self._spawn(target=self._loop, daemon=True).start()
        except Exception:  # noqa: BLE001 - no thread: the next poke tries again
            traceback.print_exc(file=sys.stderr)
            self._working = False

    def cancel(self, fid: str) -> None:
        """Stop the check of this request, if it is the one running. Only asks: the thread ends the processes and cleans."""
        with self._lock:
            if self._now and self._now[0] == fid:
                self._now[1].set()

    def recover(self) -> None:
        """At start-up: what a server that is gone was checking is ended, cleaned and due again."""
        for doc in self._flow().recover_documents():
            try:
                procs.end_left(doc, KILL_AFTER_S)
                self._archify.remove_tmp(doc.get("tmp"))
            except Exception:  # noqa: BLE001 - the others must still be cleaned
                traceback.print_exc(file=sys.stderr)

    # ---- the thread ----
    def _loop(self) -> None:
        try:
            while not self._unsaved and self._flow().documents_due():
                with self._archify.turn(self.home, WAIT_S, threading.Event(), poll_s=self._poll_s):
                    self._check_next()
        except self._archify.Busy:
            pass
        except Exception:  # noqa: BLE001 - never an end without a word; the next poke starts again
            traceback.print_exc(file=sys.stderr)
        finally:
            self._working = False

    def _check_next(self) -> None:
        flow, tmp, stop = self._flow(), self._archify.make_tmp(), threading.Event()
        try:
            job = flow.document_begin({"owner": os.getpid(), "owner_start": procs.process_start(os.getpid()) or "", "tmp": str(tmp)})
            if not job:
                return
            with self._lock:
                self._now = (job["fid"], stop)
            try:
                verdict = self._verdict(job, tmp, stop)
            except Exception:  # noqa: BLE001 - a fault of the server, not of the diagram
                traceback.print_exc(file=sys.stderr)
                verdict = diagramcheck.Verdict(diagramcheck.MACHINE, INTERNAL)
            self._end(job, verdict._replace(reason=self._words(job, tmp, verdict.reason)))
        finally:
            with self._lock:
                self._now = None
            self._archify.remove_tmp(tmp)

    def _end(self, job: dict, verdict: "diagramcheck.Verdict") -> None:
        """Give the request its result. When it cannot be recorded (a full disk) the machine failed: that is what is recorded instead, at
        once or at a later `poke`, so that a request never stays «being checked» with nobody checking it."""
        ended = (job["fid"], job["run"], job["sha"])
        try:
            self._flow().document_end(*ended, verdict)
        except Exception:  # noqa: BLE001 - whatever failed, the request must leave this state
            traceback.print_exc(file=sys.stderr)
            self._unsaved = (*ended, diagramcheck.Verdict(diagramcheck.MACHINE, INTERNAL))
            self._settle()

    def _settle(self) -> bool:
        """Record what could not be recorded. False: it still cannot be."""
        if self._unsaved:
            try:
                self._flow().document_end(*self._unsaved)
            except Exception:  # noqa: BLE001 - the next poke tries again
                traceback.print_exc(file=sys.stderr)
                return False
            self._unsaved = None
        return True

    def _verdict(self, job: dict, tmp: Path, stop: threading.Event) -> "diagramcheck.Verdict":
        folder = Path(job["dir"])
        source, candidate, page = folder / document_flow.SOURCE, tmp / document_flow.CANDIDATE, tmp / f"{job['kind']}.html"
        if not source.is_dir():                          # a restored backup does not have it
            try:
                documents.make_source(job["path"], job["commit"], source, self._secret_paths)
            except CombineError:
                return diagramcheck.Verdict(diagramcheck.MACHINE, NO_COMMIT)
        shutil.copyfile(folder / document_flow.CANDIDATE, candidate)
        raw = candidate.read_bytes()

        def started(pid: int) -> None:
            if not self._flow().document_note(job["fid"], job["run"], {"pid": pid, "pid_start": procs.process_start(pid) or ""}):
                stop.set()                               # cancelled between the start and the process

        try:
            got = self._archify.run(self.home, ["finalize", job["kind"], str(candidate), str(page), "--repo-root", str(source), "--quality", "showcase", "--json",
                                                "--candidate-sha256", job["sha"]], cwd=tmp, tmp=tmp, timeout=self._timeout, stop=stop, on_start=started, allowed=archify.SERVER)
        except archify.ArchifyError as e:
            return diagramcheck.Verdict(diagramcheck.MACHINE, str(e))
        verdict = diagramcheck.judge(got, raw, job["commit"], self._secret_paths)
        return verdict._replace(page=self._publish(job, page, source, tmp)) if verdict.state == diagramcheck.PASSED else verdict

    def _publish(self, job: dict, page: Path, *folders) -> str:
        """Put the page in the request's folder, whole or not at all, with the project's name where this machine's folders are. Returns
        the sha256 of what was written. The worker writes in that folder too: a link it left there is removed, never followed."""
        text = page.read_bytes()
        for at in map(str, (*folders, self.home)):
            for spelled in (json.dumps(at, ensure_ascii=False)[1:-1], at):          # inside JSON a Windows path has its bars doubled
                text = text.replace(os.fsencode(spelled), os.fsencode(Path(job["path"]).name))
        check = Path(job["dir"]) / document_flow.CHECK
        if check.is_symlink():
            check.unlink()
        check.mkdir(exist_ok=True)
        new = check / (document_flow.PAGE + ".tmp")
        new.unlink(missing_ok=True)
        with new.open("xb") as f:                        # never through a link made meanwhile
            f.write(text)
        os.replace(new, check / document_flow.PAGE)
        return hashlib.sha256(text).hexdigest()

    def _words(self, job: dict, tmp: Path, reason: str) -> str:
        """The reason for the page: without this machine's folders and without secrets, short."""
        for at in (str(tmp), job["dir"], str(self.home)):
            reason = reason.replace(at, "")
        return redact(reason.strip())[:document_flow.MAX_REASON]
