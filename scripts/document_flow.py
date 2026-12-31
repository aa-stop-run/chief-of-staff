"""The request of a diagram (the type `document`): created on a project's page, drawn by one worker and then checked by the server.
`Features` inherits these methods; what they apply to is said by the pipeline step (`result`), never by the request's type.

The check has no phase of its own. The worker ends, the request is stored as waiting for the user, and `verifying` says, when it is
read, that it is not the user's turn yet; the server's thread (`diagramrun.py`) takes it with `document_begin` and answers with
`document_end`. What it knows is in `f["doc"]`: the worker whose diagram it is, the run, the state (due, running, passed, refused,
error), how many times it was started and failed, whether it already went back to the worker by itself (`back`), and the sha256 of
the diagram that was judged (`sha`) and of the page the server wrote (`html`). They are kept here and not in the request's folder,
where the worker writes: a proof it could make itself would prove nothing.

A diagram is kept (`_keep_document`) only at the moment its request closes: until then the project's page shows the previous one."""
from __future__ import annotations

import json
import secrets
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import combine
import diagramcheck
import documents
import gates
import pipelines
import procs
import prompts_kinds
from feature_checks import AWAITING, CANCELLED, DONE, FAILED, FeatureError, _slug

KINDS = ("architecture", "sequence")
KIND = "document"
MAX_STARTS = 3                  # checks started for one diagram: a server that dies in the middle each time does not try for ever
MAX_FAULTS = 2                  # failures of the machine for one diagram: it is repeated once by itself
MAX_REASON = 300
CLEANUP_BACKOFF_S = 600
MAKING = ".making"              # in a request's folder until the request is recorded: only a folder with it is ever removed at start-up
CANDIDATE, PREVIOUS, REFUSAL = "candidate.json", "candidate.prev.json", "refusal.json"
SOURCE, CHECK, PAGE = "source", "check", "diagram.html"
JUDGED = ("passed", "refused", "error")
PRIVATE = ("owner", "owner_start", "pid", "pid_start", "tmp")            # who is checking: never on the page, gone when the check ends
TITLES = {"en": {"architecture": "Architecture", "sequence": "Sequence"}, "pt": {"architecture": "Arquitetura", "sequence": "Sequência"}}
WHOLE = {"en": "The architecture of the project", "pt": "A arquitetura do projeto"}

CHECKING = "the diagram is being checked: wait for it, or cancel the request"
CHECKED_AGAIN = "the diagram is being checked again: wait a moment"
INTERRUPTED = "the check was interrupted too many times"
UNKNOWN_KIND = "unknown type of diagram"
NEEDS_SUBJECT = "a sequence diagram needs a subject"
ALREADY = "this diagram is already being made"
NOT_HERE = "diagrams cannot be made here"
NOTHING_TO_VERIFY = "there is nothing to verify again: reload the page"
NO_COPY = "the code could not be copied: {0}"
NOT_KEPT = "the diagram could not be kept: {0}"
MESSAGES = (CHECKING, CHECKED_AGAIN, INTERRUPTED, UNKNOWN_KIND, NEEDS_SUBJECT, ALREADY, NOT_HERE, NOTHING_TO_VERIFY, NO_COPY, NOT_KEPT)


def document_title(kind: str, subject: str, lang: str, limit: int) -> str:
    title = TITLES[lang][kind] + (f": {subject}" if subject else "")
    return title if len(title) <= limit else title[:limit - 1].rstrip() + "…"


class DocumentFlow:
    # ---- asking for one ----
    def create_document(self, project: str, path: str, kind: str, subject: str, lang: str, commit: str, branch: str = "", phase_models=None) -> dict:
        """Create the request and start its worker. In three steps, so that nobody waits for the copy of the code: reserve it, make the
        copy without the lock, record it. A request whose copy fails is never recorded; once recorded, its folder is never removed."""
        try:
            subject = documents.clean_subject(subject)
        except ValueError as e:
            raise FeatureError(str(e)) from e
        if kind not in KINDS:
            raise FeatureError(UNKNOWN_KIND)
        if kind == "sequence" and not subject:
            raise FeatureError(NEEDS_SUBJECT)
        from features import MAX_TITLE
        lang = "pt" if lang == "pt" else "en"
        title, desc, _ = self._validate_request_fields(project, document_title(kind, subject, lang, MAX_TITLE), subject or WHOLE[lang], None, lang, KIND)
        chosen = self._clean_phase_models(phase_models, pipelines.load(pipelines.builtin_dir() / f"{KIND}.json", builtin=True).steps)
        key = (documents._key(path), kind, documents.subject_key(subject))
        fid = self._reserve_document(key, title)
        try:
            self._copy_source(fid, path, commit)
            extra = {"document": {"kind": kind, "subject": subject, "commit": commit, "branch": branch}, **({"phase_models": chosen} if chosen else {})}
            return self._record_document(fid, project, title, desc, lang, path, extra)
        finally:
            with self._lock:
                self._making.pop(key, None)

    @staticmethod
    def _document_key(f: dict) -> tuple:
        doc = f["document"]
        return documents._key(f.get("path") or ""), doc["kind"], documents.subject_key(doc["subject"])

    def open_document(self, path, kind: str, subject: str) -> bool:
        """Is this very diagram being asked for now?"""
        key = (documents._key(path), kind, documents.subject_key(subject))
        with self._lock:
            return self._document_open(self._load(), key)

    def _document_open(self, fs: list, key: tuple) -> bool:
        return key in self._making or any(f.get("document") and f["status"] not in (DONE, CANCELLED) and self._document_key(f) == key for f in fs)

    def _reserve_document(self, key: tuple, title: str) -> str:
        with self._lock:
            if self._document_open(self._load(), key):
                raise FeatureError(ALREADY)
            base = f"{_slug(title)}-{datetime.now():%y%m%d%H%M%S}"
            fid, n = base, 1
            while self._dir(fid).exists():
                n += 1
                fid = f"{base}-{n}"
            self._dir(fid).mkdir(parents=True)
            (self._dir(fid) / MAKING).touch()
            self._making[key] = fid
            return fid

    def _copy_source(self, fid: str, path: str, commit: str) -> None:
        try:
            if not self._make_source:
                raise FeatureError(NOT_HERE)
            self._make_source(path, commit, self._dir(fid) / SOURCE)
        except Exception as e:  # noqa: BLE001 - whatever failed, nothing of it stays
            self._discard_reservation(fid, path)
            raise e if isinstance(e, FeatureError) else FeatureError(NO_COPY.format(str(e)[:MAX_REASON])) from e

    def _discard_reservation(self, fid: str, path: str) -> None:
        if (self._dir(fid) / SOURCE).exists():
            combine.remove(path, str(self._dir(fid) / SOURCE))
        shutil.rmtree(self._dir(fid), ignore_errors=True)

    def _record_document(self, fid: str, project: str, title: str, desc: str, lang: str, path: str, extra: dict) -> dict:
        with self._lock:
            fs = self._load()
            try:
                f = self._new_request(fs, project, title, desc, None, lang=lang, kind=KIND, path=path, fid=fid, start=False, extra=extra)
                f["status"] = FAILED                     # until its worker starts: a server that dies here leaves something to try again
                self._save(fs)
            except Exception:
                self._discard_reservation(fid, path)
                raise
            (self._dir(fid) / MAKING).unlink(missing_ok=True)
            try:
                self._start(fs, f, "")
            except Exception as e:  # noqa: BLE001 - the request is kept (failed) so «Try again» works
                f["status"] = FAILED
                self._log(f, "diagram launch failed", f["stage"], str(e))
            self._save(fs)
            return f

    # ---- what the worker delivered ----
    def _delivers(self, f: dict) -> str:
        """The file that says the request's step has ended, when that is not its artifact."""
        return (self._stage_step(f) or {}).get("result", "") if f.get("document") else ""

    def _delivered(self, f: dict) -> str:
        """The sha256 of the diagram the request has now, or ""."""
        name = self._delivers(f)
        return gates.file_sha(self._dir(f["id"]) / name) if name else ""

    def _asks(self, fid: str) -> bool:
        """Did the worker leave something for the user? A file that cannot be read may hold a question."""
        return (self._dir(fid) / "questions.json").is_file() and self.questions(fid) != []

    def refusal(self, fid: str) -> str:
        """Why the worker's last try was refused, while no later one passed."""
        try:
            got = json.loads((self._dir(fid) / REFUSAL).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return str(got.get("reason") or "")[:MAX_REASON] if isinstance(got, dict) else ""

    def _with_refusal(self, f: dict, feedback: str) -> str:
        """What a new worker is told: what it was asked to change, and why the last try was refused."""
        why = self.refusal(f["id"]) if self._delivers(f) else ""
        return "\n\n".join(x for x in (feedback, prompts_kinds.DOC_REFUSED[self._lang(f)].format(reason=why) if why else "") if x)

    def _refused_words(self, f: dict) -> str:
        """Why the server refused the diagram the request has now, for the worker that will change it; "" when it did not."""
        doc = f.get("doc") or {}
        if doc.get("state") != "refused" or doc.get("worker") != f["worker_id"]:
            return ""
        return prompts_kinds.DOC_REFUSED[self._lang(f)].format(reason=doc.get("reason", ""))

    def _put_aside(self, f: dict):
        """A new round begins: the diagram of the last one must not be taken for its own. Returns what puts it back."""
        name = self._delivers(f)
        now, old = self._dir(f["id"]) / (name or CANDIDATE), self._dir(f["id"]) / PREVIOUS
        if not name or not now.is_file():
            return lambda: None
        now.replace(old)
        return lambda: old.replace(now)

    # ---- the check, as the request sees it ----
    def verifying(self, f: dict) -> bool:
        """Is the diagram waiting for the server's check, or being checked? Worked out when it is read: there is no moment between the
        worker's end and the check in which the card would ask for a decision."""
        if f["status"] != AWAITING or not self._delivers(f):
            return False
        doc = f.get("doc") or {}
        mine = doc.get("worker") == f["worker_id"]
        return (not mine or doc.get("state") in ("due", "running")) and (self._dir(f["id"]) / self._delivers(f)).is_file()

    def _checked(self, f: dict) -> dict:
        """What the server checked and passed for the request's worker, for the gate; {} when it did not pass."""
        doc = f.get("doc") or {}
        return {"candidate": doc.get("sha", ""), "html": doc.get("html", "")} if doc.get("state") == "passed" and doc.get("worker") == f["worker_id"] else {}

    def _recheck(self, f: dict) -> bool:
        """A diagram already judged is due again when the same worker delivered another (once it has stopped: a request that closes ends
        its worker), or when it passed and its page is gone or is another one (a restored backup). The caller saves."""
        doc = f.get("doc") or {}
        if f["status"] != AWAITING or doc.get("state") not in JUDGED or doc.get("worker") != f["worker_id"]:
            return False
        now = self._delivered(f)
        if not now:
            return False
        if now != doc.get("sha"):
            if self._is_busy(f["worker_id"]):
                return False
        elif doc["state"] != "passed" or (doc.get("html") and gates.file_sha(self._dir(f["id"]) / CHECK / PAGE) == doc["html"]):
            return False
        f["doc"] = {**doc, "state": "due", "starts": 0, "errors": 0}
        return True

    def documents_due(self) -> bool:
        """Is there a diagram to check that nobody is checking?"""
        with self._lock:
            fs = self._load()
            asked = [f for f in fs if f.get("document")]
            if any([self._recheck(f) for f in asked]):              # a list, not a generator: every one is looked at
                self._save(fs)
            return any(self._is_due(f) for f in asked)

    def _is_due(self, f: dict) -> bool:
        doc = f.get("doc") or {}
        return self.verifying(f) and not (doc.get("worker") == f["worker_id"] and doc.get("state") == "running")

    def document_begin(self, owner: dict) -> "dict | None":
        """Take the next diagram to check. The caller already holds the machine's turn, so waiting for it is never a start."""
        with self._lock:
            fs = self._load()
            for f in fs:
                if not f.get("document") or not self._is_due(f):
                    continue
                doc = f.get("doc") or {}
                if doc.get("worker") != f["worker_id"]:              # another worker's diagram: only the automatic round is remembered
                    doc = {"worker": f["worker_id"], "back": doc.get("back", 0), "starts": 0, "errors": 0}
                if doc["starts"] >= MAX_STARTS:
                    f["doc"] = {**doc, "state": "error", "reason": INTERRUPTED, "sha": self._delivered(f)}
                    self._log(f, "diagram check failed", f["stage"], INTERRUPTED)
                    self._save(fs)
                    continue
                f["doc"] = {**doc, "state": "running", "run": secrets.token_hex(4), "starts": doc["starts"] + 1, "reason": "", **owner}
                self._save(fs)
                asked = f["document"]
                return {"fid": f["id"], "run": f["doc"]["run"], "sha": self._delivered(f), "kind": asked["kind"], "path": f.get("path", ""), "commit": asked["commit"],
                        "dir": str(self._dir(f["id"]))}
            return None

    def _running(self, fs: list, fid: str, run: str) -> "dict | None":
        """The request, while it still wants this run."""
        f = next((x for x in fs if x["id"] == fid), None)
        doc = (f or {}).get("doc") or {}
        return f if f and f["status"] == AWAITING and doc.get("run") == run and doc.get("state") == "running" else None

    def document_note(self, fid: str, run: str, patch: dict) -> bool:
        """Remember what the run started. False: the request no longer wants it (cancelled), and it must stop."""
        with self._lock:
            fs = self._load()
            f = self._running(fs, fid, run)
            if not f:
                return False
            f["doc"] = {**f["doc"], **patch}
            self._save(fs)
            return True

    def document_end(self, fid: str, run: str, sha: str, verdict: "diagramcheck.Verdict") -> bool:
        """What the check of the diagram with this sha256 said. False: the request no longer wants it. When it passed, the page that was
        checked is already in the request's folder."""
        with self._lock:
            fs = self._load()
            f = self._running(fs, fid, run)
            if not f:
                return False
            f["doc"] = {**{k: v for k, v in f["doc"].items() if k not in PRIVATE}, "reason": verdict.reason[:MAX_REASON]}
            if self._delivered(f) != sha:                            # another diagram was delivered meanwhile
                f["doc"].update(state="due", reason="")
            else:
                f["doc"].update(sha=sha, html=verdict.page)
                if verdict.state == diagramcheck.PASSED:
                    self._document_passed(fs, f)
                elif verdict.state == diagramcheck.REFUSED:
                    self._document_refused(fs, f)
                else:
                    self._document_fault(f)
            self._save(fs)
            return True

    def _document_passed(self, fs: list, f: dict) -> None:
        f["doc"]["state"] = "passed"
        self._log(f, "diagram verified", f["stage"])
        if self.questions(f["id"]) != []:                            # a question, or no file that says there is none: the user decides
            return
        try:
            self._approve(fs, f)
        except FeatureError as e:
            f["doc"]["reason"] = str(e)[:MAX_REASON]
            self._document_fault(f)

    def _document_refused(self, fs: list, f: dict) -> None:
        doc = f["doc"]
        doc["state"] = "refused"
        self._log(f, "diagram refused", f["stage"], doc["reason"])
        if self._asks(f["id"]) or doc.get("back", 0) >= 1:           # an open question is answered first; and it goes back by itself only once
            return
        doc["back"] = 1
        self._log(f, "diagram fixes", f["stage"], "round 1 of 1")
        try:
            self._start(fs, f, prompts_kinds.DOC_REFUSED[self._lang(f)].format(reason=doc["reason"]))
        except FeatureError as e:
            self._log(f, "automatic fixes failed", f["stage"], str(e))

    def _document_fault(self, f: dict) -> None:
        """The machine failed, not the diagram: once more by itself, without a worker, and then the user says when."""
        doc = f["doc"]
        doc["errors"] = doc.get("errors", 0) + 1
        doc["state"] = "due" if doc["errors"] < MAX_FAULTS else "error"
        self._log(f, "diagram check failed", f["stage"], doc["reason"])

    def verify_again(self, fid: str) -> dict:
        """«Verify again», after the machine failed: the same diagram, without a worker."""
        with self._lock:
            fs = self._load()
            f = self._get(fs, fid)
            doc = f.get("doc") or {}
            if self._recheck(f):                                     # another diagram was delivered since: it is checked, whatever was said of the last
                self._save(fs)
                return f
            if f["status"] != AWAITING or doc.get("state") != "error" or doc.get("worker") != f["worker_id"]:
                raise FeatureError(NOTHING_TO_VERIFY)
            f["doc"] = {**doc, "state": "due", "starts": 0, "errors": 0, "reason": ""}
            self._save(fs)
            return f

    def _drop_document(self, f: dict) -> None:
        """The request ends or starts another round of the user's: stop its check and forget it (the caller saves)."""
        doc = f.pop("doc", None) or {}
        if self._verifier is not None and doc.get("state") == "running":
            self._verifier.cancel(f["id"])

    # ---- keeping it ----
    def new_page(self, fid: str) -> "Path | None":
        """The checked page of a request that waits for the user, only while it is the very one that was checked."""
        with self._lock:
            f = next((x for x in self._load() if x["id"] == fid), None)
            if not f or not f.get("document") or f["status"] != AWAITING or self.verifying(f):
                return None
            checked = self._checked(f)
        d = self._dir(fid)
        return d / CHECK / PAGE if gates.run("document_verified", {}, gates.GateCtx(d, checked=checked)).code == "ok" else None

    def _keep_document(self, f: dict) -> None:
        """The checked page becomes the project's diagram. The gate has just confirmed the page and the drawing."""
        d, doc = self._dir(f["id"]), f["document"]
        try:
            if not self._keep:
                raise FeatureError(NOT_HERE)
            files = diagramcheck.cited(json.loads((d / CANDIDATE).read_text(encoding="utf-8")))
            self._keep(f, d / CHECK / PAGE, {
                "id": documents.doc_id(f["path"], doc["kind"], documents.subject_key(doc["subject"]), "", ""), "kind": doc["kind"], "subject": doc["subject"],
                "lang": self._lang(f), "folder": "", "commit": doc["commit"], "branch": doc["branch"], "at": time.time(), "files": files, "cost": 0, "unpriced": False,
                "request": f["id"], "path": f["path"]})
        except (OSError, ValueError) as e:
            raise FeatureError(NOT_KEPT.format(getattr(e, "strerror", None) or e)) from e

    # ---- housekeeping ----
    def _read_strict(self) -> "list | None":
        """The list of requests exactly as it is, or None when it is not there, cannot be read or is not a list. Never moves the file."""
        try:
            got = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return got if isinstance(got, list) else None

    def recover_documents(self) -> list:
        """At start-up: the checks a server that is gone left half-way are due again, and the folders it reserved and never recorded are
        removed. Returns what those checks had started, for `diagramrun` to end."""
        with self._lock:
            known = self._read_strict()
            if known is None:
                if (self.root / "features").is_dir():
                    print("[diagrams] the list of requests could not be read: no folder is cleaned", file=sys.stderr)
                return []
            self._clean_reservations({f.get("id"): f for f in known if isinstance(f, dict)})
            fs, left = self._load(), []
            for f in fs:
                doc = f.get("doc") or {}
                if doc.get("state") == "running" and not procs.owner_alive(doc):
                    left.append(doc)
                    f["doc"] = {**{k: v for k, v in doc.items() if k not in PRIVATE}, "state": "due"}
            if left:
                self._save(fs)
            return left

    def _clean_reservations(self, known: dict) -> None:
        """Only a folder with the mark, of no request, and with nothing in it but what the reservation made."""
        for mark in (self.root / "features").glob(f"*/{MAKING}"):
            folder = mark.parent
            if folder.name in self._making.values():
                continue
            if folder.name in known:
                mark.unlink(missing_ok=True)
            elif {p.name for p in folder.iterdir()} <= {MAKING, SOURCE, pipelines_snapshot()}:
                shutil.rmtree(folder, ignore_errors=True)            # git forgets the copy at the next `worktree prune` (make_source)

    def remove_sources(self) -> None:
        """Remove the copies of the code and of the checked page of the diagrams' requests that are closed. Goes by the requests in the
        list, never by one that is missing. One that cannot be removed (a lock on Windows) waits; this never raises into the ticker."""
        with self._lock:
            closed = [(f["id"], f.get("path", "")) for f in self._load() if f.get("document") and f["status"] in (DONE, CANCELLED)]
        now = time.monotonic()
        for fid, path in closed:
            source, check = self._dir(fid) / SOURCE, self._dir(fid) / CHECK
            if not (source.exists() or check.exists()) or now < self._sources_after.get(fid, 0):
                continue
            try:
                if source.exists():
                    combine.remove(path, str(source))
                shutil.rmtree(check, ignore_errors=True)
            except Exception as e:  # noqa: BLE001 - housekeeping must never bring the server's ticker down
                print(f"[diagrams] {fid}: {e}", file=sys.stderr)
            if source.exists() or check.exists():
                self._sources_after[fid] = now + CLEANUP_BACKOFF_S


def pipelines_snapshot() -> str:
    from features import PIPELINE_SNAPSHOT
    return PIPELINE_SNAPSHOT
