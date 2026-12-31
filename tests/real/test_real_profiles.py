"""REAL `claude --bg` on a generated profile (opt-in: CHIEF_REAL_TESTS=1, then `python -m pytest tests/real/test_real_profiles.py -q -s`).

A worker is started with the command `chief.build_command` makes and a settings file `profiles` wrote, against a local server that speaks
just enough of the Messages API. No Anthropic account is involved and no token is spent: the environment is emptied, Claude Code gets a
configuration folder of its own (so a background service of its own), and every credential around the profile is made up. What must hold:
only the profile's own key (or `no-auth`) reaches the server, the window is respected, and Bash works without the auto mode: no check is
asked for, a risky command waits for the user's answer and a push is refused. The test-slot guard refuses a heavy run on a hand-written profile, a generated one and without a profile.
The server writes down only values it knows; anything else is recorded as UNEXPECTED, never its content."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import chief  # noqa: E402
import profilerules  # noqa: E402
import profiles  # noqa: E402
import workerask  # noqa: E402

pytestmark = [pytest.mark.real, pytest.mark.skipif(os.environ.get("CHIEF_REAL_TESTS") != "1", reason="real Claude Code: set CHIEF_REAL_TESTS=1"),
              pytest.mark.skipif(not Path("/proc").is_dir(), reason="it finds what it started through /proc (Linux)")]
CASE_S = 60
KNOWN = {"": "", "Bearer no-auth": "Bearer no-auth", "Bearer key-from-command": "Bearer key-from-command", "key-from-command": "key-from-command"}


class Server(ThreadingHTTPServer):
    """Asks for one Bash command, then ends the turn; lets every action checked by the auto mode through."""
    daemon_threads = True

    def __init__(self, command: str):
        super().__init__(("127.0.0.1", 0), Handler)
        self.command, self.seen = command, []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def messages(self) -> list:
        return [x for x in self.seen if x["path"].startswith("/v1/messages")]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, body: bytes, ctype="application/json", code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(b'{"data": []}', code=200 if self.path.startswith("/v1/models") else 404)
    do_HEAD = do_GET

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            d = json.loads(raw)
        except ValueError:
            d = {}
        tools = [t.get("name") for t in d.get("tools", [])]
        done, check = "tool_result" in json.dumps(d.get("messages", [])), b"<block>" in raw and "Bash" not in tools
        self.server.seen.append({"path": self.path, "model": d.get("model"), "check": check, "done": done,
                                 "auth": KNOWN.get(self.headers.get("Authorization", ""), "UNEXPECTED"), "key": KNOWN.get(self.headers.get("x-api-key", ""), "UNEXPECTED"),
                                 "own": [k.lower() for k in self.headers if k.lower().startswith("x-own")]})
        if "count_tokens" in self.path:
            return self._reply(b'{"input_tokens": 100}')
        content, stop = {"type": "text", "text": "<block>no</block>" if check else "[DONE] ok"}, "end_turn"
        if "Bash" in tools and not done:
            content, stop = {"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": self.server.command, "description": "make a file"}}, "tool_use"
        base = {"id": f"msg_{time.time_ns()}", "type": "message", "role": "assistant", "model": d.get("model"), "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}
        if not d.get("stream"):
            return self._reply(json.dumps({**base, "content": [content], "stop_reason": stop}).encode())
        text = content["type"] == "text"
        events = [("message_start", {"message": {**base, "content": [], "stop_reason": None}}),
                  ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""} if text else {**content, "input": {}}}),
                  ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": content["text"]} if text else
                                           {"type": "input_json_delta", "partial_json": json.dumps(content["input"])}}),
                  ("content_block_stop", {"index": 0}), ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}), ("message_stop", {})]
        self._reply("".join(f"event: {t}\ndata: {json.dumps({'type': t, **o})}\n\n" for t, o in events).encode(), "text/event-stream")


class Box:
    """A Claude Code of its own: its folders, an environment full of made-up credentials, and the end of all it started."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="cprof-"))
        self.config, self.project = self.dir / "cfg", self.dir / "project"
        self.config.mkdir()
        self.project.mkdir()
        (self.config / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "projects": {str(self.project): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
        (self.config / "settings.json").write_text(json.dumps({"apiKeyHelper": "echo users-own-key", "customHeadersHelper": "echo '{\"X-Own\": \"users-own-header\"}'",
                                                               "env": {"DO_NOT_TRACK": "1"}}), encoding="utf-8")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.dir), "LANG": "C.UTF-8", "CLAUDE_CONFIG_DIR": str(self.config), "ANTHROPIC_API_KEY": "made-up-key",
                    "CLAUDE_CODE_OAUTH_TOKEN": "made-up-login", "CLAUDE_CODE_USE_BEDROCK": "1", "DISABLE_TELEMETRY": "1", "ANTHROPIC_CUSTOM_HEADERS": "X-Own-Env: made-up"}

    def start(self, monkeypatch, api: dict) -> str:
        """A worker on a profile with these fields; its session id."""
        monkeypatch.setattr(chief, "CFG", {**chief.CFG, "model_profiles": {"probe": {"settings": str(profiles.path_of("probe")), "api": api}}})
        profiles.write_file("probe", api)
        name, cmd, _ = chief.build_command({"slug": "p", "name": "P", "path": str(self.project), "hub": ""}, "Make the file.", None, "probe", (), "probe")
        assert "--plugin-dir" in cmd and any(c.startswith("--disallowedTools=") for c in cmd) and cmd.count("--settings") == 1
        return self.run(cmd)

    def run(self, cmd: list) -> str:
        r = subprocess.run(cmd, cwd=self.project, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        m = re.search(r"backgrounded\s*·\s*([0-9a-f]{6,})", r.stdout + r.stderr)
        assert m, (r.stdout + r.stderr)[-600:]
        return m[1]

    def transcript(self, worker: str) -> str:
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in self.config.glob(f"projects/*/{worker}*.jsonl"))

    def close(self):
        """Ends only the processes that carry this box's configuration folder, then deletes it."""
        mark = f"CLAUDE_CONFIG_DIR={self.config}".encode()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for proc in Path("/proc").glob("[0-9]*"):
                try:
                    if mark in (proc / "environ").read_bytes().split(b"\0"):
                        os.kill(int(proc.name), sig)
                except OSError:
                    continue
            time.sleep(1)
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def box():
    if not shutil.which("claude"):
        pytest.skip("claude is not installed")
    chief.STATE.mkdir(parents=True)
    b = Box()
    yield b
    b.close()


def until(done, seconds=CASE_S) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if done():
            return True
        time.sleep(0.3)
    return bool(done())


def api(url: str, **kw) -> dict:
    return profilerules.check_api({"base_url": url, "model": "my-model", "context": 131072, **kw})


@pytest.mark.parametrize("command,auth,key", [("", "Bearer no-auth", ""), ("echo key-from-command", "Bearer key-from-command", "key-from-command")], ids=["no key", "command"])
def test_only_the_profiles_own_credential_arrives_and_bash_works(box, monkeypatch, command, auth, key):
    made = box.project / "made" / "file.txt"
    server = Server(f"mkdir -p {made.parent} && python3 -c \"open('{made}','w').write('x')\"")
    # the form refuses `echo`; here it stands for the user's own program, so the fields skip that check
    worker = box.start(monkeypatch, {**api(server.url), "key_command": command})
    assert until(lambda: made.exists() and any(m["done"] for m in server.messages())), (server.seen, box.transcript(worker)[-1500:])
    got = server.messages()
    print({"requests": len(got), "auth": sorted({m["auth"] for m in got}), "x-api-key": sorted({m["key"] for m in got}), "models": sorted({m["model"] for m in got})})
    assert {m["auth"] for m in got} == {auth} and {m["key"] for m in got} == {key}
    assert not any(m["own"] for m in got) and {m["model"] for m in got} == {"my-model"}
    assert not any(m["check"] for m in got), "the auto mode's check was asked for"


def test_the_window_is_respected(box, monkeypatch):
    server = Server("true")
    worker = box.start(monkeypatch, {**api(server.url), "context": 16384})          # below what the form takes: too small for the first request
    assert until(lambda: re.search(r"[Cc]ontext limit|[Pp]rompt is too long", box.transcript(worker))), box.transcript(worker)[-1500:]
    assert not [m for m in server.messages() if "count_tokens" not in m["path"]]


def test_a_running_worker_keeps_the_address_it_started_with(box, monkeypatch):
    begun, made = box.project / "begun", box.project / "made.txt"
    old, new = Server(f"touch {begun} && sleep 15 && touch {made}"), Server("true")
    worker = box.start(monkeypatch, api(old.url))
    assert until(begun.exists), (old.seen, box.transcript(worker)[-1500:])
    profiles.write_file("probe", api(new.url))
    assert until(lambda: any(m["done"] for m in [*old.messages(), *new.messages()]))
    print({"old": len(old.messages()), "new": len(new.messages())})
    assert any(m["done"] for m in old.messages()) and not new.messages()              # what the confirmation tells the user


# ---- the risk hook reaches a real worker, and its question the dashboard ----
@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_a_risky_command_asks_on_the_dashboard(box, monkeypatch, decision):
    """`git reset --hard` really runs when it is allowed: the box's project is a new, empty folder with no repository."""
    asks, made = chief.STATE / "asks", box.project / "ran.txt"
    server = Server("git reset --hard; touch ran.txt")
    worker = box.start(monkeypatch, api(server.url))
    assert until(lambda: workerask.pending(asks, None)), (server.seen, box.transcript(worker)[-1500:])
    (asked,) = workerask.pending(asks, None)
    assert asked["kind"] == "permission" and "git reset --hard" in asked["what"] and not made.exists()
    workerask.answer(asks, asked["id"], {"decision": decision})
    assert until(lambda: any(m["done"] for m in server.messages())), (server.seen, box.transcript(worker)[-1500:])
    assert made.exists() is (decision == "allow") and not any(m["check"] for m in server.messages())


def test_a_push_is_refused_without_asking(box, monkeypatch):
    server = Server("git -C . push; touch ran.txt")
    worker = box.start(monkeypatch, api(server.url))
    assert until(lambda: any(m["done"] for m in server.messages()) and '"tool_result"' in box.transcript(worker)), (server.seen, box.transcript(worker)[-1500:])
    assert "left to the user" in box.transcript(worker).split('"tool_result"', 1)[1]
    assert not (box.project / "ran.txt").exists() and workerask.pending(chief.STATE / "asks", None) == []


# ---- the test-slot guard reaches a real worker, however it is started ----
def start_guarded(box, monkeypatch, server, kind: str) -> str:
    """A worker in a normal phase (no commands of its own), on a hand-written profile, a generated one or without a profile."""
    if kind == "generated":
        return box.start(monkeypatch, api(server.url))
    project = {"slug": "p", "name": "P", "path": str(box.project), "hub": ""}
    if kind == "hand-written":
        file = box.dir / "hand.settings.json"
        file.write_text(json.dumps(profiles.settings_for(api(server.url))), encoding="utf-8")
        monkeypatch.setattr(chief, "CFG", {**chief.CFG, "model_profiles": {"probe": {"settings": str(file)}}})
        return box.run(chief.build_command(project, "Go.", None, "probe", (), "probe")[1])
    # no profile: the only endpoint is the one of the environment, with a made-up key Claude Code was told to accept
    (box.config / "settings.json").write_text("{}", encoding="utf-8")
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_CUSTOM_HEADERS"):
        box.env.pop(name)
    box.env["ANTHROPIC_BASE_URL"] = server.url
    about = box.config / ".claude.json"
    about.write_text(json.dumps({**json.loads(about.read_text(encoding="utf-8")),
                                 "customApiKeyResponses": {"approved": [box.env["ANTHROPIC_API_KEY"][-20:]], "rejected": []}}), encoding="utf-8")
    cmd = chief.build_command(project, "Go.", "auto", "opus", (), "probe")[1]
    assert "--settings" not in cmd
    # without an account the auto mode refuses by itself: allow the command, so that only the guard can stop it
    cmd[cmd.index("--permission-mode") + 1] = "acceptEdits"
    cmd.insert(cmd.index("--"), "--allowedTools=Bash(python3:*),Bash(touch:*)")
    return box.run(cmd)


def check_endpoint(server, kind: str) -> None:
    if kind != "no profile":
        assert {m["model"] for m in server.messages()} == {"my-model"} and {m["auth"] for m in server.messages()} == {"Bearer no-auth"}


STARTS = pytest.mark.parametrize("kind", ["hand-written", "generated", "no profile"])


@STARTS
def test_the_guard_refuses_a_heavy_run(box, monkeypatch, kind):
    server = Server("python3 -m pytest --co -q ; touch ran.txt")
    worker = start_guarded(box, monkeypatch, server, kind)
    assert until(lambda: any(m["done"] for m in server.messages()) and '"tool_result"' in box.transcript(worker)), (server.seen, box.transcript(worker)[-1500:])
    result = box.transcript(worker).split('"tool_result"', 1)[1]
    assert "run this through the test slot" in result, result[:1500]
    assert not (box.project / "ran.txt").exists()
    check_endpoint(server, kind)


@STARTS
def test_the_guard_lets_a_light_command_run(box, monkeypatch, kind):
    server = Server("touch ran.txt")
    worker = start_guarded(box, monkeypatch, server, kind)
    assert until(lambda: (box.project / "ran.txt").exists() and any(m["done"] for m in server.messages())), (server.seen, box.transcript(worker)[-1500:])
    check_endpoint(server, kind)
