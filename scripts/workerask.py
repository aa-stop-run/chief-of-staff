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
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomicio  # noqa: E402
from masking import mask, visible  # noqa: E402

ID_RE = re.compile(r"[0-9a-f]{8}-\d{10,25}")
POLL_S = 0.5
HOOK_TIMEOUT_S = 7 * 24 * 3600          # a worker may wait for the user over a weekend
BEAT_S, STALE_S = 5, 30                  # the hook touches its request this often; older than STALE_S, nobody is there to take an answer
GRACE_S = 60                             # how long, without a break, a request must look like nobody's before it is removed
LEFTOVER_S = 3600
MAX_SHOWN, MAX_MESSAGE = 8000, 2000
QUESTION_TOOL, SHELLS = "AskUserQuestion", ("Bash", "PowerShell")


def request_file(folder, rid: str) -> Path:
    return Path(folder) / f"{rid}.json"


def answer_file(folder, rid: str) -> Path:
    return Path(folder) / f"{rid}.answer"


def _unlink(path: Path) -> bool:
    """Remove a file, trying again while another process has it open (Windows). False when it is still there."""
    for _ in range(10):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            time.sleep(0.05)
    return False


def _write_private(path: Path, text: str) -> None:
    """Write a file only this user can read, complete before it has its name."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    tmp.replace(path)


def submit(folder, event: dict) -> str:
    """Record what Claude Code is asking; returns its id. The raw input stays on this machine, readable by the user only."""
    rid = f"{event['session_id'][:8]}-{time.time_ns()}"
    if not ID_RE.fullmatch(rid):
        raise ValueError("unexpected session id")
    data = {"id": rid, "worker": rid[:8], "at": time.time(), "tool": str(event["tool_name"]), "input": dict(event["tool_input"]),
            "cwd": str(event.get("cwd") or "")}
    _write_private(request_file(folder, rid), json.dumps(data, ensure_ascii=False))
    return rid


def _read(path: Path) -> dict | None:
    """A request, or None when the file cannot be read now or is not one."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = (isinstance(d, dict) and d.get("id") == path.stem and ID_RE.fullmatch(path.stem) and isinstance(d.get("input"), dict)
          and isinstance(d.get("tool"), str) and isinstance(d.get("at"), (int, float)))
    return {**d, "worker": path.stem[:8], "cwd": str(d.get("cwd") or "")} if ok else None


def _safe(text) -> str:
    return visible(mask(str(text or ""))[0])


def _questions(inp: dict) -> list:
    """The questions as they were asked; a thing that is not one is left out."""
    found = inp.get("questions")
    return [{"question": q["question"], "header": str(q.get("header") or ""), "multi": bool(q.get("multiSelect")),
             "options": [{"label": str(o["label"]), "description": str(o.get("description") or "")}
                         for o in (q["options"] if isinstance(q.get("options"), list) else []) if isinstance(o, dict) and o.get("label")]}
            for q in (found if isinstance(found, list) else []) if isinstance(q, dict) and isinstance(q.get("question"), str)]


def view(d: dict) -> dict:
    """What the dashboard shows of a request: everything that decides what will happen (the whole command, where, and every other
    option of the call), without credentials. `hidden` and `cut` say that the user is not seeing all of it."""
    inp, base = d["input"], {"id": d["id"], "worker": d["worker"], "at": d["at"], "tool": _safe(d["tool"]), "cwd": _safe(d["cwd"])}
    questions = _questions(inp) if d["tool"] == QUESTION_TOOL else []
    if questions:
        return {**base, "kind": "question", "questions": [
            {**q, "question": _safe(q["question"]), "header": _safe(q["header"]),
             "options": [{k: _safe(v) for k, v in o.items()} for o in q["options"]]} for q in questions]}
    shell = d["tool"] in SHELLS and isinstance(inp.get("command"), str)
    rest = {k: v for k, v in inp.items() if k not in ("command", "description")} if shell else {}
    what, hid = mask(inp["command"] if shell else json.dumps(inp, ensure_ascii=False, indent=1))
    also, hid2 = mask(json.dumps(rest, ensure_ascii=False)) if rest else ("", False)
    what, also = visible(what), visible(also)
    return {**base, "kind": "permission", "what": what[:MAX_SHOWN], "also": also[:MAX_SHOWN], "why": _safe(inp.get("description"))[:MAX_MESSAGE] if shell else "",
            "hidden": hid or hid2, "cut": len(what) > MAX_SHOWN or len(also) > MAX_SHOWN}


_gone: dict = {}                 # request file -> since when it has been seen, without a break, as nobody's (one server per folder)
_lock = threading.Lock()


def _age(path: Path, now: float) -> float:
    return now - path.stat().st_mtime


def _sweep(folder: Path, now: float) -> None:
    """Remove what a hook or a server that died in the middle left behind."""
    for p in folder.iterdir():
        if p.suffix in (".tmp", ".answer", ".taken") and _age(p, now) > LEFTOVER_S:
            _unlink(p)


def _waits(folder: Path, p: Path, states: dict | None, now: float) -> dict | None:
    """The view of one request when it still waits for the user. One whose hook no longer runs, or whose worker is not blocked, is not
    shown; when that lasts GRACE_S without a break it was settled elsewhere and is removed, which ends its hook."""
    d, key = _read(p), str(p)
    if d is None or answer_file(folder, p.stem).exists():
        return None
    if _age(p, now) <= STALE_S and (states is None or states.get(d["worker"]) == "blocked"):
        _gone.pop(key, None)
        return view(d)
    if states is not None and now - _gone.setdefault(key, now) > GRACE_S and _unlink(p):
        _gone.pop(key, None)
    return None


def pending(folder, states: dict | None, now: float | None = None) -> list:
    """The requests that wait for the user, oldest first. `states`: worker id -> state now; None when claude could not be asked (then
    nothing is judged). A file that cannot be read never hides the others."""
    folder, now, out = Path(folder), time.time() if now is None else now, []
    if not folder.is_dir():
        return out
    for p in sorted(folder.glob("*.json")):
        try:
            v = _waits(folder, p, states, now)
        except OSError:                                    # taken away or locked while it was looked at: the next refresh tells
            continue
        if v:
            out.append(v)
    try:
        _sweep(folder, now)
    except OSError:
        pass
    return sorted(out, key=lambda v: v["at"])


def _answers(inp: dict, given) -> dict:
    """The tool's input with the user's answers. `given`: {"<question number>": {"options": [numbers], "note": words}}."""
    asked, out = _questions(inp), {}
    for i, q in enumerate(asked):
        g = given.get(str(i)) if isinstance(given, dict) else None
        picked, note = (g.get("options") or [], g.get("note") or "") if isinstance(g, dict) else ([], "")
        if not isinstance(note, str) or not isinstance(picked, list) or not all(type(n) is int and 0 <= n < len(q["options"]) for n in picked):
            raise ValueError("answer every question (at most 2000 characters each)")
        text = " — ".join(x for x in (", ".join(q["options"][n]["label"] for n in picked), note.strip()) if x)
        if not text or len(note) > MAX_MESSAGE:
            raise ValueError("answer every question (at most 2000 characters each)")
        out[q["question"]] = f"{out[q['question']]}; {text}" if q["question"] in out else text
    return {**inp, "answers": out}


def _decision(d: dict, body: dict) -> dict:
    message = body.get("message", "")
    if body.get("decision") not in ("allow", "deny"):
        raise ValueError("the answer is allow or deny")
    if not isinstance(message, str) or len(message) > MAX_MESSAGE:
        raise ValueError("the explanation is too long (at most 2000 characters)")
    if body["decision"] == "deny":
        said = message.strip()
        return {"behavior": "deny", "message": f"The user refused this from the dashboard and says: {said}" if said else
                "The user refused this from the dashboard. Do not retry it another way: carry on without it, or end and say what you need it for."}
    if d["tool"] == QUESTION_TOOL:
        return {"behavior": "allow", "updatedInput": _answers(d["input"], body.get("answers"))}
    return {"behavior": "allow"}


def decide(folder, rid, body: dict) -> None:
    """Write the user's decision on one request for its hook. Raises ValueError with the reason when it cannot be."""
    if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
        raise ValueError("this request is not known")
    with _lock:
        d = _read(request_file(folder, rid))
        if d is None or answer_file(folder, rid).exists():
            raise ValueError("this request was already answered or the worker moved on")
        _write_private(answer_file(folder, rid), json.dumps(
            {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": _decision(d, body)}}, ensure_ascii=False))


def answer(folder, rid, body: dict, wait_s: float = 6.0) -> None:
    """`decide`, and see that the hook took it: an answer nobody took is withdrawn and said, never reported as sent."""
    decide(folder, rid, body)
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if not answer_file(folder, rid).exists():
            return
        time.sleep(0.1)
    try:
        answer_file(folder, rid).unlink()
    except FileNotFoundError:                             # taken at the last moment
        return
    except OSError:
        pass
    raise ValueError("the worker did not take the answer: answer it in its terminal, or stop it")


def write_plugin(folder, name: str, description: str, hooks: dict) -> Path:
    """A Claude Code plugin that only carries `hooks` ({event: [...]}), written when missing or out of date; its folder."""
    folder = Path(folder)
    files = {folder / ".claude-plugin" / "plugin.json": {"name": name, "version": "1.0.0", "description": description},
             folder / "hooks" / "hooks.json": {"hooks": hooks}}
    for path, data in files.items():
        text = json.dumps(data, indent=1)
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomicio.write_text(path, text)
    return folder


def plugin(state) -> Path:
    """The folder of the plugin every worker is launched with, written when missing or out of date."""
    command = f'"{Path(sys.executable).as_posix()}" "{Path(__file__).resolve().as_posix()}" "{(Path(state) / "asks").as_posix()}"'
    return write_plugin(Path(state) / "worker-plugin", "chief-worker", "Asks the user on the Chief's dashboard",
                        {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S}]}]})


def _calls(path, tool: str, inp: dict) -> tuple:
    """(open, ended): the ids in the session's log of the calls equal to this one, without and with a result."""
    made, ended = set(), set()
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"tool_use"' not in line and '"tool_result"' not in line:
                continue
            try:
                blocks = (json.loads(line).get("message") or {}).get("content")
            except (ValueError, AttributeError):
                continue
            for b in blocks if isinstance(blocks, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == tool and b.get("input") == inp:
                    made.add(b.get("id"))
                elif isinstance(b, dict) and b.get("type") == "tool_result":
                    ended.add(b.get("tool_use_id"))
    return made - ended, made & ended


class _Log:
    """The session's log, watched for this call getting its result: then it was answered in the terminal."""

    def __init__(self, event: dict):
        self.args = (event.get("transcript_path"), event["tool_name"], event["tool_input"])
        self.size, self.before = -1, self._look()[1]

    def _look(self) -> tuple:
        try:
            self.size = os.stat(self.args[0]).st_size
            return _calls(*self.args)
        except (OSError, TypeError):
            return {None}, set()

    def settled(self) -> bool:
        try:
            if os.stat(self.args[0]).st_size == self.size:
                return False
        except (OSError, TypeError):
            return False
        still, ended = self._look()
        return not still and bool(ended - self.before)


def _take(folder, rid: str) -> bytes | None:
    """The decision, when there is one. Taking it is one rename, so it is either this hook's or withdrawn by the server, never both."""
    taken = Path(folder) / f"{rid}.taken"
    try:
        answer_file(folder, rid).replace(taken)
    except OSError:                                       # not there yet, or still open in another process: look again
        return None
    for _ in range(20):
        try:
            return taken.read_bytes()
        except OSError:
            time.sleep(0.05)
    raise OSError("the decision could not be read")


def main(folder: str) -> None:
    """The hook: record the request, wait for the decision, print it. Ends without a word when the request disappears. While it waits it
    touches the request file, which is how the dashboard knows that somebody will take the answer."""
    event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    rid, log, beat = submit(folder, event), _Log(event), time.monotonic()
    try:
        while request_file(folder, rid).exists():
            said = _take(folder, rid)
            if said is not None:
                sys.stdout.buffer.write(said)
                sys.stdout.buffer.flush()
                return
            if time.monotonic() - beat > BEAT_S:
                beat = time.monotonic()
                if log.settled():
                    return
                try:
                    os.utime(request_file(folder, rid))
                except OSError:
                    pass
            time.sleep(POLL_S)
    finally:
        for p in (request_file(folder, rid), answer_file(folder, rid), Path(folder) / f"{rid}.taken"):
            _unlink(p)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as e:  # noqa: BLE001 - without a decision Claude Code shows its normal prompt
        print(f"workerask: {e}", file=sys.stderr)
