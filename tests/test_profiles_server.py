"""Model profiles over HTTP (`/api/settings/profile_save|profile_remove`, the motives in the page's language), on a server in this process."""
import json
import os
import stat
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import profilerules as rules  # noqa: E402
import profiles  # noqa: E402
from test_modelsettings import world  # noqa: E402

KEY = "sk-abcdefghijklmnopqrstuvwx"
FIELDS = {"base_url": "http://127.0.0.1:1", "model": "my-model", "context": 131072}


class Web:
    def __init__(self, server, httpd):
        self.s, self.port = server, httpd.server_address[1]

    def ask(self, path, body=None, **headers):
        data = None if body is None else json.dumps(body).encode()
        base = {"Content-Type": "application/json", "X-Token": self.s.TOKEN, "Origin": f"http://127.0.0.1:{self.port}"}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers={**base, **{k.replace("_", "-"): v for k, v in headers.items()}})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def save(self, name, create=False, expect="", lang="en", **changes):
        return self.ask("/api/settings/profile_save", {"name": name, "create": create, "changes": changes, "expect": expect}, X_Lang=lang)

    def section(self, **headers):
        status, got = self.ask("/api/settings", **headers)
        assert status == 200, got
        return got["profiles"]


@pytest.fixture
def web(tmp_path, monkeypatch):
    import server as s
    chief.STATE.mkdir(parents=True)
    cfg = {"vault": "", "roots": [], "extras": [], "ignore": [], "models": ["opus"], "model_profiles": {}}
    (chief.HOME / "projects.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(chief, "CFG", cfg)
    monkeypatch.setattr(chief, "sessions_checked", lambda: [])
    monkeypatch.setattr(chief, "load_projects", lambda: [])
    monkeypatch.setattr(s.settings, "github_status", lambda: {})
    monkeypatch.setattr(s, "FEATURES", world(tmp_path)[0])
    chief._HEALTH.clear()
    profiles.PROBLEMS.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
    monkeypatch.setattr(s, "PORT", httpd.server_address[1])
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Web(s, httpd)
    httpd.shutdown()
    httpd.server_close()
    chief._HEALTH.clear()
    profiles.PROBLEMS.clear()


def test_a_new_profile_is_offered_at_once(web):
    old = os.umask(0o002)
    try:
        status, r = web.save("new", create=True, **FIELDS)
    finally:
        os.umask(old)
    assert status == 200 and r == {"saved": True, "health": {"code": None, "state": "down"}, "notices": ["no_price"]}
    path = chief.HOME / "profiles" / "new.settings.json"
    assert json.loads(path.read_text(encoding="utf-8")) == profiles.settings_for(rules.check_api(FIELDS))
    assert os.name == "nt" or stat.S_IMODE(path.stat().st_mode) == 0o600
    menu = web.ask("/api/phase-models?kind=feature")[1]
    assert "new" in chief.models() and "new" in json.dumps(menu) and [p["name"] for p in web.section()["profiles"]] == ["new"]


def test_a_pasted_key_is_never_repeated(web, capfd):
    before = (chief.HOME / "projects.json").read_bytes()
    for name, field in (("a", "key_command"), ("a", "base_url"), ("a", "model"), ("a", "small_model"), ("a", "health"), ("a", "fallback"), (KEY, "model"), ("a", KEY)):
        status, r = web.save(name, create=True, **{**FIELDS, field: KEY})
        assert status == 400 and KEY not in json.dumps(r), field
        status, r = web.save("a", create=True, lang="pt", **{**FIELDS, "key_command": f"tool --token {KEY}"})
        assert status == 400 and KEY not in json.dumps(r)
    out = capfd.readouterr()
    assert KEY not in out.out + out.err and (chief.HOME / "projects.json").read_bytes() == before
    assert not any(KEY.encode() in p.read_bytes() for p in chief.HOME.rglob("*") if p.is_file())


def test_the_confirmation_and_the_removal(web):
    program = json.dumps(sys.executable)
    status, r = web.save("new", create=True, **FIELDS, key_command=f"{program} key.py")
    assert status == 200 and r["saved"] is False and [x["code"] for x in r["confirm"]["reasons"]] == ["command"]
    assert web.save("new", create=True, expect=r["confirm"]["expect"], **FIELDS, key_command=f"{program} key.py")[1]["saved"] is True
    assert web.ask("/api/settings/profile_remove", {"name": "new"}) == (200, {"removed": True, "file_left": ""})
    status, r = web.ask("/api/settings/profile_remove", {"name": "new"}, X_Lang="pt")
    assert status == 400 and r["error"] == "perfil desconhecido"


def test_a_refusal_is_in_the_users_language(web):
    assert web.save("opus", create=True, lang="pt", **FIELDS)[1]["error"] == "esse nome é de um modelo do Claude ou do sistema: escolhe outro"
    assert web.save("new", create=True, lang="pt", **{**FIELDS, "base_url": "http://pc/v1"})[1]["error"] == "o Claude Code acrescenta /v1/messages sozinho: usa http://pc"


def test_neither_the_probe_nor_the_sessions_wait_inside_the_locks(web, monkeypatch):
    held = []

    def free():
        done = []

        def take():                                  # another thread can have both at once
            with web.s.FEATURES.holding(), chief.config_edit():
                done.append(1)
        t = threading.Thread(target=take, daemon=True)
        t.start()
        t.join(3)
        held.append(not done)
    monkeypatch.setattr(chief, "_probe_code", lambda url, timeout=3: free())
    monkeypatch.setattr(chief, "sessions_checked", lambda: free() or [])
    assert web.save("new", create=True, **FIELDS)[0] == 200 and web.save("new", model="b")[0] == 200
    assert web.ask("/api/settings/profile_remove", {"name": "new"})[1]["removed"] is True
    assert held == [False] * 4                       # two saves asked the server, one edit and the removal asked for the sessions


def test_without_the_token_nothing_is_saved(web):
    before = (chief.HOME / "projects.json").read_bytes()
    for action in ("profile_save", "profile_remove"):
        req = urllib.request.Request(f"http://127.0.0.1:{web.port}/api/settings/{action}", data=b'{"name": "x"}', headers={"Origin": f"http://127.0.0.1:{web.port}"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=20)
        assert e.value.code == 403
    assert (chief.HOME / "projects.json").read_bytes() == before


def test_problems_follow_the_page_language(web, tmp_path, monkeypatch):
    chief.CFG = {**chief.CFG, "model_profiles": {"rel": {"settings": "x.json"}, "zero": {"settings": str(tmp_path / "z.json"), "max_running": 0},
                                                "disk": {"settings": str(tmp_path / "d.json")}}}
    profiles.PROBLEMS["disk"] = profiles.FILE_FAILED.format("No space left on device")
    en = {"rel": ["ignored: the path of the settings file must be absolute"], "zero": ["max_running is not a whole number of 1 or more: there is no limit"],
          "disk": ["the profile's settings file could not be written (No space left on device)"]}
    pt = {"rel": ["ignorado: o caminho do ficheiro de settings tem de ser absoluto"], "zero": ["max_running não é um número inteiro de 1 ou mais: não há limite"],
          "disk": ["não foi possível escrever o ficheiro de settings do perfil (No space left on device)"]}

    def problems(**headers):
        return {p["name"]: p["problems"] for p in web.section(**headers)["profiles"]}
    assert problems(X_Lang="pt") == pt and problems() == en and problems(X_Lang="pt") == pt
    assert profiles.PROBLEMS["disk"] == en["disk"][0]


def test_start_up_writes_the_files_before_the_workers_and_never_stops(web, monkeypatch):
    order = []

    class Fake:
        def __init__(self, *a):
            order.append("port")

        def serve_forever(self):
            order.append("serve")
    s = web.s
    monkeypatch.setattr(sys, "argv", ["server.py"])
    monkeypatch.setattr(s, "ThreadingHTTPServer", Fake)
    monkeypatch.setattr(s, "SERVER", None)
    monkeypatch.setattr(s, "demo", types.SimpleNamespace(DEMO_PORT=1), raising=False)          # only imported in the demo
    monkeypatch.setattr(s.home, "ensure", lambda h: None)
    monkeypatch.setattr(s.control, "announce", lambda *a: None)
    monkeypatch.setattr(s.atexit, "register", lambda *a: None)
    monkeypatch.setattr(s, "RUNS", None)
    monkeypatch.setattr(s, "_ticker", lambda: order.append("ticker"))

    def rewrite():
        order.append("files")
        raise ValueError("broken")
    monkeypatch.setattr(profiles, "rewrite_all", rewrite)
    for demo, expected in ((False, ["port", "files", "ticker", "serve"]), (True, ["port", "ticker", "serve"])):
        order.clear()
        monkeypatch.setattr(s, "DEMO", demo)
        s.main()
        assert sorted(order) == sorted(expected) and order[:len(expected) - 2] == expected[:-2]
