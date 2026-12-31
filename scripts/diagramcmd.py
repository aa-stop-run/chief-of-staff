"""What the worker of a diagram may run, and the only way its diagram is delivered:

    python scripts/archify.py --home <home> guide|draft|build --request <id>

    guide   how to write this type of diagram
    draft   the evidence of the subject, from the request's own copy of the code
    build   draws `diagram.json`, checks it in Chrome and, only when it passes, writes the request's `candidate.json`

Exit codes: 0 done, 3 refused (change the drawing), 4 busy (try again later), 5 the machine failed (not the drawing), 2 not a
request this command serves. With 3, 4 and 5 the reason is the first line written.

It takes a request's id and no path: the type, the subject and the commit come from the Chief's list of requests, never from a file
in the request's folder, which the worker may write. The server checks every diagram again (`diagramrun.py`)."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path

import archify
import atomicio
import diagramcheck
import home as homemod

DONE, INVALID, REFUSED, BUSY, MACHINE = 0, 2, 3, 4, 5
KINDS = ("architecture", "sequence")
WAIT_S = 360                    # how long a build waits for its turn: the server may be checking another diagram
RUN_S = 120
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,80}")
COMPACT = "## Compact graphs"
DEFAULT_QUESTION = {"en": "What are the main parts of this project and how do they work together?",
                    "pt": "Quais são as partes principais deste projeto e como trabalham em conjunto?"}
MAX_DETAIL = 6000
CANDIDATE, REFUSAL, DRAWING, SOURCE, DRAFT = "candidate.json", "refusal.json", "diagram.json", "source", "draft"

NOT_SERVED = "this request does not exist, is not a diagram or is not being worked on"
NO_DRAFT = "there is no draft yet: run the draft command first"
NO_DRAWING = "write diagram.json first"
IS_BUSY = "another diagram is being checked: try again in a few minutes"


def request_of(home, fid: str) -> "dict | None":
    """The request, only when it is a diagram that a worker is drawing now. Reads and never writes the list."""
    if not ID_RE.fullmatch(fid or ""):
        return None
    try:
        rows = json.loads((homemod.state_dir(home) / "features.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    f = next((x for x in rows if isinstance(x, dict) and x.get("id") == fid), None) if isinstance(rows, list) else None
    doc = f.get("document") if f else None
    return f if isinstance(doc, dict) and doc.get("kind") in KINDS and f.get("status") == "working" else None


def compact_format(home) -> str:
    """The section of Archify's own guide with the short format `build` takes."""
    text = (archify.folder(home) / "references" / "repository-authoring.md").read_text(encoding="utf-8")
    start = text.find(COMPACT)
    if start < 0:
        return ""
    end = text.find("\n## ", start)
    return text[start:end if end > 0 else len(text)].strip()


def _fail(code: int, reason: str, detail: str = "") -> int:
    print(" ".join(reason.split()))
    if detail:
        print(detail)
    return code


def _outcome(got: dict) -> "tuple | None":
    """(exit code, reason) when `guide` or `draft` did not end well."""
    if got["why"]:
        return MACHINE, diagramcheck.TOO_LONG if got["why"] == "timeout" else diagramcheck.STOPPED
    if got["rc"] == 0:
        return None
    said = archify.last_json(got["output"]).get("diagnostics") or []
    first = next((str(d["message"]) for d in said if isinstance(d, dict) and d.get("message")), "")
    return MACHINE, first or got["output"].strip()[-300:] or diagramcheck.NO_REASON


class Command:
    def __init__(self, home: Path, f: dict, tmp: Path):
        self.home, self.f, self.doc, self.tmp = home, f, f["document"], tmp
        self.dir = homemod.state_dir(home) / "features" / f["id"]

    def _archify(self, *args) -> dict:
        return archify.run(self.home, list(args), cwd=self.tmp, tmp=self.tmp, timeout=RUN_S, stop=threading.Event(), on_start=lambda pid: None,
                           allowed=archify.WORKER)

    def guide(self) -> int:
        got = self._archify("guide", "--draft", self.doc["kind"])
        bad = _outcome(got)
        if bad:
            return _fail(*bad)
        print(got["output"].strip() + "\n\n" + compact_format(self.home))
        return DONE

    def draft(self) -> int:
        brief = self.tmp / "brief.md"             # a file of ours: Archify opens a brief that is the path of a file, and a subject may be one
        subject = (self.doc.get("subject") or "").strip()
        brief.write_text(subject or DEFAULT_QUESTION.get(self.f.get("lang"), DEFAULT_QUESTION["en"]), encoding="utf-8")
        out = self.dir / DRAFT
        shutil.rmtree(out, ignore_errors=True)
        got = self._archify("draft", self.doc["kind"], "--repo-root", str(self.dir / SOURCE), "--brief", str(brief), "--out-dir", str(out), "--json")
        bad = _outcome(got)
        if bad:
            return _fail(*bad)
        evidence = archify.last_json(got["output"]).get("evidenceFile")
        if not evidence:
            return _fail(MACHINE, diagramcheck.NO_JSON)
        print(evidence)
        return DONE

    def _session(self) -> "Path | None":
        found = sorted((self.dir / DRAFT).glob("**/session-*.json"), key=lambda p: p.stat().st_mtime)
        return found[-1] if found else None

    def build(self) -> int:
        session, drawing = self._session(), self.dir / DRAWING
        if not session:
            return _fail(REFUSED, NO_DRAFT)
        if drawing.is_symlink() or not drawing.is_file():
            return _fail(REFUSED, NO_DRAWING)
        with archify.turn(self.home, WAIT_S, threading.Event()):
            got = self._archify("build", "--session", str(session), "--patch", str(drawing), "--out-dir", str(self.tmp / "out"), "--json")
        raw = self._built(got)
        from chief import secret_paths
        verdict = diagramcheck.judge(got, raw, self.doc["commit"], secret_paths)
        reason = verdict.reason.replace(str(self.tmp), "")
        if verdict.state == diagramcheck.PASSED:
            atomicio.write_text(self.dir / CANDIDATE, raw.decode("utf-8"))
            (self.dir / REFUSAL).unlink(missing_ok=True)
            print("the diagram passed and was delivered")
            return DONE
        if verdict.state == diagramcheck.MACHINE:
            return _fail(MACHINE, reason)
        atomicio.write_text(self.dir / REFUSAL, json.dumps({"reason": reason, "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False))
        return _fail(REFUSED, reason, self._detail(got))

    def _built(self, got: dict) -> bytes:
        """The drawing Archify says it checked, only from the temporary folder of this run; b"" matches no check."""
        spec = archify.last_json(got["output"]).get("specification")
        file = Path(str(spec.get("path") or "")) if isinstance(spec, dict) else Path()
        return file.read_bytes() if file.is_file() and self.tmp.resolve() in file.resolve().parents else b""

    def _detail(self, got: dict) -> str:
        """Everything Archify said about the drawing, so that one round can fix all of it."""
        said = archify.last_json(got["output"]).get("diagnostics") or []
        return json.dumps(said, ensure_ascii=False).replace(str(self.tmp), "")[:MAX_DETAIL] if said else ""


class _Once(argparse.Action):
    """An option given twice is an error: the rule that lets the worker run this reads the first, and argparse would keep the last."""

    def __call__(self, parser, namespace, value, option=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"{option} was given twice")
        setattr(namespace, self.dest, value)


def _parse(argv: list) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="archify.py", description="The diagram of a request of the Chief", allow_abbrev=False)
    ap.add_argument("--home", default=None, action=_Once)
    ap.add_argument("command", choices=("guide", "draft", "build"))
    ap.add_argument("--request", required=True, action=_Once)
    return ap.parse_args(argv)


def _stop_on_sigterm() -> None:
    """End through the `finally` blocks, so that the browser, the temporary folder and the turn never outlive this process."""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))


def main(argv: list) -> int:
    args = _parse(argv)
    home = Path(args.home).expanduser().resolve() if args.home else homemod.default_home()
    f = request_of(home, args.request)
    if not f:
        return _fail(INVALID, NOT_SERVED)
    _stop_on_sigterm()
    tmp = None
    try:
        tmp = archify.make_tmp()
        return getattr(Command(home, f, tmp), args.command)()
    except archify.Busy:
        return _fail(BUSY, IS_BUSY)
    except (archify.ArchifyError, OSError) as e:
        return _fail(MACHINE, str(e)[:300])
    finally:
        archify.remove_tmp(tmp)
