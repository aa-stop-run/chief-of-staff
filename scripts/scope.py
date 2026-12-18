"""Scope check of a new request: pure helpers to find the earlier open requests of the same project it must be compared with,
to read the worker's decision and to render the open requests for its prompt."""
import json
from pathlib import Path

CHECKED_KINDS = frozenset({"feature", "fix", "maintenance"})
MAX_CANDIDATES = 15
MAX_FILES = 40
DECISIONS = ("independent", "same", "overlap")

_LABELS = {
    "en": {"kind": "Type", "stage": "Phase", "status": "Status", "desc": "Description", "files": "Files", "none": "(none known)"},
    "pt": {"kind": "Tipo", "stage": "Fase", "status": "Estado", "desc": "Descrição", "files": "Ficheiros", "none": "(nenhum conhecido)"},
}


def eligible(f: dict) -> bool:
    """Only features, fixes and maintenance that are not a part of a split, an integration or marked to skip the check."""
    return f.get("kind") in CHECKED_KINDS and not (f.get("part") or f.get("integration") or f.get("scope_skip"))


def is_open(f: dict, landed) -> bool:
    if f.get("status") not in ("done", "cancelled"):
        return True
    return f.get("status") == "done" and not landed(f)


def candidates(new: dict, fs: list, landed) -> list:
    """Earlier (created, position in `fs`) eligible open requests of the new one's project, oldest first; at most
    MAX_CANDIDATES, keeping the most recent ones when there are more."""
    index = {id(f): i for i, f in enumerate(fs)}
    mine = index.get(id(new))
    if mine is None:
        mine = next((i for i, f in enumerate(fs) if f.get("id") == new.get("id")), len(fs))
    limit = (new.get("created") or "", mine)
    found = []
    for i, f in enumerate(fs):
        if i == mine or f.get("id") == new.get("id"):
            continue
        if f.get("project") != new.get("project") or not eligible(f) or not is_open(f, landed):
            continue
        key = (f.get("created") or "", i)
        if key < limit:
            found.append((key, f))
    found.sort(key=lambda p: p[0])
    return [f for _, f in found][-MAX_CANDIDATES:]


def _ids(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
        return None
    return list(value)


def read_decision(path: Path):
    """The worker's `scope.json`, normalised, or None when missing or invalid."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    decision = data.get("decision")
    if decision == "independent":
        return {"decision": "independent"}
    if decision not in DECISIONS:
        return None
    ids = _ids(data["requests"] if "requests" in data else data.get("request"))
    if ids is None:
        return None
    reason = data.get("reason")
    return {"decision": decision, "requests": ids, "reason": reason if isinstance(reason, str) else ""}


def render_open_requests(cands: list, files_of, lang: str) -> str:
    t = _LABELS.get(lang, _LABELS["en"])
    blocks = []
    for f in cands:
        files = list(files_of(f) or [])[:MAX_FILES]
        listing = "\n".join(f"  - {p}" for p in files) if files else f"  {t['none']}"
        blocks.append(
            f"## {f.get('id', '')}: {f.get('title', '')}\n"
            f"- {t['kind']}: {f.get('kind', '')}\n- {t['stage']}: {f.get('stage', '')}\n- {t['status']}: {f.get('status', '')}\n"
            f"- {t['desc']}: {f.get('desc', '')}\n- {t['files']}:\n{listing}")
    return "\n\n".join(blocks)
