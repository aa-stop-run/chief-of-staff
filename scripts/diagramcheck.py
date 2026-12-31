"""What a diagram must meet to be kept. One set of rules for the worker's command (`diagramcmd.py`) and for the server
(`diagramrun.py`), so the worker is never told «passed» about something the server then refuses for another reason. No processes.

Three answers: it passed; it was refused (the drawing must change); or the machine failed (no Chrome, a timeout: the drawing is
not at fault, and nobody should be asked to change it). A code this file does not know counts as a refusal."""
from __future__ import annotations

import hashlib
import json
import re
from typing import NamedTuple

import archify

GATES = ("validate", "deliver", "check", "browser-check")
PASSED, REFUSED, MACHINE = "passed", "refused", "machine"
# Never the prefix `viewer/chrome-`: `viewer/chrome-legend-clearance` is about the diagram's own frame, not about the browser.
MACHINE_CODES = frozenset({
    "viewer/chrome-unavailable", "viewer/chrome-startup-timeout", "viewer/browser-check-runtime", "viewer/temp-cleanup-incomplete",
    "viewer/evidence-cleanup-incomplete", "viewer/evidence-path-conflict", "viewer/evidence-write", "viewer/artifact-snapshot",
    "viewer/sidecar-directory-identity", "validate/temp-cleanup-incomplete", "output/write", "repository-evidence/git-unavailable",
    "repository-evidence/git-command", "repository-evidence/object-unavailable"})
MACHINE_PREFIXES = ("finalize/", "delivery/")
_DRAWING_CODES = frozenset({"finalize/showcase-warnings"})
_URL = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*:|//)", re.I)
_ORIGIN = re.compile(r"(?:https?://[^\s/\\?#]+/|ssh://git@[^\s/\\?#]+/|git@[^\s/:\\?#]+:)[^\s\\?#]+", re.I)

NO_JSON = "Archify gave no result"
TOO_LONG = "the check took too long"
STOPPED = "the check was stopped"
NO_REASON = "Archify failed without saying why"
NOT_A_DRAWING = "the diagram is not a valid file"
GATE = "a check did not pass: {0}"
UNVERIFIED = "the cited lines were not confirmed at the requested commit"
OTHER_FILE = "the file that was checked is not the one delivered"
OTHER_COMMIT = "the diagram names another commit than the one requested"
TWO_COMMITS = "the diagram compares two commits: only one is accepted"
LOGO = "the diagram loads a logo from an address: use a name from the list, or none"
SECRET = "the diagram cites a file named like a secret: {0}"
MESSAGES = (NO_JSON, TOO_LONG, STOPPED, NO_REASON, NOT_A_DRAWING, GATE, UNVERIFIED, OTHER_FILE, OTHER_COMMIT, TWO_COMMITS, LOGO, SECRET)


class Verdict(NamedTuple):
    state: str
    reason: str = ""
    files: tuple = ()
    page: str = ""                 # the sha256 of the page the server wrote, when it passed


def _walk(node):
    """Every object inside a JSON value."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def cited(candidate: dict) -> list:
    """The paths the drawing cites, each once, in order."""
    refs = (r for d in _walk(candidate) for key in ("sources", "citations") if isinstance(d.get(key), list) for r in d[key])
    return list(dict.fromkeys(r["path"] for r in refs if isinstance(r, dict) and isinstance(r.get("path"), str)))


def is_machine(code: str) -> bool:
    return code in MACHINE_CODES or (code.startswith(MACHINE_PREFIXES) and code not in _DRAWING_CODES)


def _remote_logo(brand) -> bool:
    return bool(_URL.match(brand)) if isinstance(brand, str) else isinstance(brand, dict) and "url" in brand


def problems(candidate: dict, commit: str, secret_paths) -> list:
    """What Archify accepts and the Chief does not."""
    meta = candidate.get("meta")
    repo = meta.get("repository") if isinstance(meta, dict) else None
    repo = repo if isinstance(repo, dict) else {}
    out = [OTHER_COMMIT] if repo.get("revision") != commit else []
    if "base_revision" in repo:
        out.append(TWO_COMMITS)
    if any(_remote_logo(d.get("brand")) for d in _walk(candidate)):
        out.append(LOGO)
    return out + [SECRET.format(p) for p in secret_paths(cited(candidate))]


def judge(run: dict, candidate: bytes, commit: str, secret_paths) -> Verdict:
    """The verdict on `candidate` from what `archify.run` returned for its build or finalize."""
    if run["why"]:
        return Verdict(MACHINE, TOO_LONG if run["why"] == "timeout" else STOPPED)
    said = archify.last_json(run["output"])
    if not said:
        return Verdict(MACHINE, NO_JSON)
    found = [d for d in said.get("diagnostics") or [] if isinstance(d, dict) and d.get("severity") != "warning"]
    first = next((str(d.get("message") or d.get("code")) for d in found), NO_REASON)
    if said.get("status") == "skipped":
        return Verdict(MACHINE, first)
    if said.get("ok") is not True:
        real = [d for d in found if not is_machine(str(d.get("code", "")))]
        return Verdict(REFUSED, str(real[0].get("message") or real[0].get("code"))) if real else Verdict(MACHINE, first)
    return _judge_passed(said, candidate, commit, secret_paths)


def _judge_passed(said: dict, candidate: bytes, commit: str, secret_paths) -> Verdict:
    gates = said.get("gates") if isinstance(said.get("gates"), dict) else {}
    missing = [g for g in GATES if gates.get(g) != "pass"]
    if missing:
        return Verdict(REFUSED, GATE.format(", ".join(missing)))
    refs = said.get("repositoryReferences")
    if not isinstance(refs, dict) or refs.get("status") != "verified" or refs.get("revision") != commit:
        return Verdict(REFUSED, UNVERIFIED)
    spec = said.get("specification")
    if not isinstance(spec, dict) or spec.get("sha256") != hashlib.sha256(candidate).hexdigest():
        return Verdict(REFUSED, OTHER_FILE)
    try:
        drawing = json.loads(candidate)
    except ValueError:
        drawing = None
    if not isinstance(drawing, dict):
        return Verdict(REFUSED, NOT_A_DRAWING)
    wrong = problems(drawing, commit, secret_paths)
    return Verdict(REFUSED, wrong[0]) if wrong else Verdict(PASSED, "", tuple(cited(drawing)))


def origin_ok(url: str) -> bool:
    """Does Archify accept this `origin`? It needs a remote address (https, ssh as `git`); a folder of this machine is refused."""
    return bool(_ORIGIN.fullmatch((url or "").strip()))
