"""What a running worker asks the user, answered from the dashboard.

A background worker that needs a permission, or calls AskUserQuestion, stops until somebody answers in its terminal. Claude Code runs
the `PermissionRequest` hooks at that moment: every worker the Chief launches carries a small plugin (`plugin`, given with
`--plugin-dir`, which a model profile accepts too) whose hook is this file. The hook writes what is asked to `<state>/asks/<id>.json` and
waits; the dashboard shows it and writes the user's decision to `<id>.answer`; the hook hands that to Claude Code and both files go.

An answer is for ONE request: there is no «always allow», and Claude Code still applies its deny rules to an allowed call. The prompt
stays answerable in the worker's terminal; the request is dropped once the worker is no longer waiting. Whatever goes wrong here ends the
hook without a decision, which leaves the normal prompt.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomicio  # noqa: E402
from workerlog import SECRET_RE  # noqa: E402

ID_RE = re.compile(r"[0-9a-f]{8}-\d{10,25}")
POLL_S = 0.5
HOOK_TIMEOUT_S = 7 * 24 * 3600          # a worker may wait for the user over a weekend
GRACE_S = 60                             # how long a request outlives a worker that is not seen waiting (its state is read every few seconds)
MAX_SHOWN, MAX_MESSAGE = 8000, 2000
QUESTION_TOOL = "AskUserQuestion"


def request_file(folder, rid: str) -> Path:
    return Path(folder) / f"{rid}.json"


def answer_file(folder, rid: str) -> Path:
    return Path(folder) / f"{rid}.answer"


def submit(folder, event: dict) -> str:
    """Record what Claude Code is asking; returns its id. The raw input stays on this machine, readable by the user only."""
    rid = f"{event['session_id'][:8]}-{time.time_ns()}"
    if not ID_RE.fullmatch(rid):
        raise ValueError("unexpected session id")
    Path(folder).mkdir(parents=True, exist_ok=True)
    data = {"id": rid, "worker": rid[:8], "at": time.time(), "tool": str(event["tool_name"]), "input": dict(event["tool_input"])}
    tmp = Path(folder) / f"{rid}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    tmp.replace(request_file(folder, rid))
    return rid


def _read(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("input"), dict) else None
    except (OSError, ValueError):
        return None


def _shown(text: str) -> tuple:
    """(the text without credentials, something was hidden, it was cut)."""
    safe = SECRET_RE.sub("[removed]", text)
    return safe[:MAX_SHOWN], safe != text, len(safe) > MAX_SHOWN


def _questions(inp: dict) -> list:
    out = []
    for q in inp.get("questions") or []:
        if isinstance(q, dict) and isinstance(q.get("question"), str):
            out.append({"question": q["question"], "header": str(q.get("header") or ""), "multi": bool(q.get("multiSelect")),
                        "options": [{"label": str(o.get("label") or ""), "description": str(o.get("description") or "")}
                                    for o in q.get("options") or [] if isinstance(o, dict)]})
    return out


def view(d: dict) -> dict:
    """What the dashboard shows of a request: the whole command, or the tool's input, without credentials."""
    inp, base = d["input"], {"id": d["id"], "worker": d["worker"], "at": d["at"], "tool": d["tool"]}
    questions = _questions(inp) if d["tool"] == QUESTION_TOOL else []
    if questions:
        return {**base, "kind": "question", "questions": questions}
    command = inp.get("command")
    what, hidden, cut = _shown(command if isinstance(command, str) else json.dumps(inp, ensure_ascii=False, indent=1))
    return {**base, "kind": "permission", "what": what, "why": _shown(str(inp.get("description") or ""))[0], "hidden": hidden, "cut": cut}


def pending(folder, states: dict | None) -> list:
    """The requests that wait for the user, oldest first. `states`: worker id -> state now; None when claude could not be asked (then
    nothing is judged). A request whose worker is no longer waiting was settled elsewhere: it is removed, which ends its hook."""
    out = []
    for p in sorted(Path(folder).glob("*.json")) if Path(folder).is_dir() else []:
        d = _read(p)
        if not ID_RE.fullmatch(p.stem) or d is None or answer_file(folder, p.stem).exists():
            continue
        if states is None or states.get(d["worker"]) == "blocked":
            out.append(view(d))
        elif time.time() - d["at"] > GRACE_S:
            p.unlink(missing_ok=True)
    return sorted(out, key=lambda v: v["at"])


def _answers(inp: dict, given) -> dict:
    asked = [q["question"] for q in _questions(inp)]
    if not isinstance(given, dict) or set(given) != set(asked) or not all(
            isinstance(v, str) and v.strip() and len(v) <= MAX_MESSAGE for v in given.values()):
        raise ValueError("answer every question (at most 2000 characters each)")
    return {**inp, "answers": {q: given[q].strip() for q in asked}}


def answer(folder, rid, body: dict) -> None:
    """Record the user's decision on one request. Raises ValueError with the reason when it cannot be."""
    if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
        raise ValueError("this request is not known")
    d = _read(request_file(folder, rid))
    if d is None or answer_file(folder, rid).exists():
        raise ValueError("this request was already answered or the worker moved on")
    message = body.get("message", "")
    if body.get("decision") not in ("allow", "deny"):
        raise ValueError("the answer is allow or deny")
    if not isinstance(message, str) or len(message) > MAX_MESSAGE:
        raise ValueError("the explanation is too long (at most 2000 characters)")
    if body["decision"] == "deny":
        said = message.strip()
        decision = {"behavior": "deny", "message": f"The user refused this from the dashboard and says: {said}" if said else
                    "The user refused this from the dashboard. Do not retry it another way: carry on without it, or end and say what you need it for."}
    elif d["tool"] == QUESTION_TOOL:
        decision = {"behavior": "allow", "updatedInput": _answers(d["input"], body.get("answers"))}
    else:
        decision = {"behavior": "allow"}
    atomicio.write_text(answer_file(folder, rid), json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}, ensure_ascii=False))


def plugin(state) -> Path:
    """The folder of the plugin every worker is launched with, written when missing or out of date."""
    folder = Path(state) / "worker-plugin"
    command = f'"{Path(sys.executable).as_posix()}" "{Path(__file__).resolve().as_posix()}" "{(Path(state) / "asks").as_posix()}"'
    files = {folder / ".claude-plugin" / "plugin.json": {"name": "chief-worker", "version": "1.0.0", "description": "Asks the user on the Chief's dashboard"},
             folder / "hooks" / "hooks.json": {"hooks": {"PermissionRequest": [{"matcher": "*", "hooks": [
                 {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S}]}]}}}
    for path, data in files.items():
        text = json.dumps(data, indent=1)
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomicio.write_text(path, text)
    return folder


def main(folder: str) -> None:
    """The hook: record the request, wait for the decision, print it. Ends without a word when the request disappears."""
    rid = submit(folder, json.loads(sys.stdin.buffer.read().decode("utf-8")))
    try:
        while request_file(folder, rid).exists():
            if answer_file(folder, rid).exists():
                sys.stdout.buffer.write(answer_file(folder, rid).read_bytes())
                return
            time.sleep(POLL_S)
    finally:
        request_file(folder, rid).unlink(missing_ok=True)
        answer_file(folder, rid).unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as e:  # noqa: BLE001 - without a decision Claude Code shows its normal prompt
        print(f"workerask: {e}", file=sys.stderr)
