"""Model profiles in Settings (scripts/profiles.py): the generated settings file, adding, editing and removing."""
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomicio  # noqa: E402
import chief  # noqa: E402
import masking  # noqa: E402
import profilerules as pr  # noqa: E402
import profiles  # noqa: E402
import usage  # noqa: E402
from features import AWAITING, CANCELLED, DONE, FAILED, WORKING  # noqa: E402
from test_modelsettings import world  # noqa: E402

KEY = "sk-abcdefghijklmnopqrstuvwx"
API = {"base_url": "http://pc:4000", "model": "my-model", "context": 131072}
LITERAL = """{
  "env": {
    "ANTHROPIC_BASE_URL": "http://pc:4000",
    "ANTHROPIC_AUTH_TOKEN": "no-auth",
    "ANTHROPIC_MODEL": "my-model",
    "ANTHROPIC_DEFAULT_FABLE_MODEL": "my-model",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "my-model",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "my-model",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "small",
    "CLAUDE_CODE_SUBAGENT_MODEL": "my-model",
    "CLAUDE_CODE_AUTO_MODE_MODEL": "my-model",
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "131072",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "131072",
    "ANTHROPIC_API_KEY": "",
    "ANTHROPIC_CUSTOM_HEADERS": "",
    "DISABLE_TELEMETRY": "",
    "DO_NOT_TRACK": "",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "",
    "CLAUDE_CODE_DISABLE_FEATURE_FLAGS": "",
    "CLAUDE_CODE_USE_BEDROCK": "",
    "CLAUDE_CODE_USE_MANTLE": "",
    "CLAUDE_CODE_USE_VERTEX": "",
    "CLAUDE_CODE_USE_FOUNDRY": "",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS": "",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD": ""
  },
  "apiKeyHelper": "",
  "customHeadersHelper": ""
}
"""


class NoRequests:
    """The requests, when none matters."""
    def waiting_on(self, name):
        return []

    def profile_uses(self, name):
        return []


@pytest.fixture
def env(monkeypatch, tmp_path):
    """projects.json with a manual profile; no server, no sessions, and every program found."""
    chief.HOME.mkdir(parents=True)
    chief.STATE.mkdir(parents=True)
    file, manual = chief.HOME / "projects.json", tmp_path / "qwen.settings.json"
    manual.write_text('{"env": {"MINE": "1"}}', encoding="utf-8")

    def put(**kw):
        cfg = {"vault": "", "roots": [], "models": ["opus", "sonnet"], "keep": {"me": 1},
               "model_profiles": {"qwen": {"settings": str(manual), "local": True, "note": "mine"}}, **kw}
        file.write_text(json.dumps(cfg), encoding="utf-8")
        monkeypatch.setattr(chief, "CFG", dict(cfg))
    put()
    chief._HEALTH.clear()
    profiles.PROBLEMS.clear()
    monkeypatch.setattr(chief, "_probe_code", lambda url, timeout=3: 200)
    monkeypatch.setattr(chief, "sessions_checked", lambda: [])
    monkeypatch.setattr(profiles.shutil, "which", lambda p: p)
    yield put, file, manual
    chief._HEALTH.clear()
    profiles.PROBLEMS.clear()


def cfg() -> dict:
    return json.loads((chief.HOME / "projects.json").read_text(encoding="utf-8"))


def entry(name) -> dict:
    return cfg()["model_profiles"][name]


def generated(name) -> dict:
    return json.loads(profiles.path_of(name).read_text(encoding="utf-8"))


def disk() -> dict:
    """Every byte a refusal must leave alone."""
    return {str(p): p.read_bytes() for p in chief.HOME.rglob("*") if p.is_file() and p.parent.name in (chief.HOME.name, "profiles")}


def save(name, create=False, expect="", features=None, **changes) -> dict:
    return profiles.commit(profiles.prepare({"name": name, "create": create, "changes": changes, "expect": expect}), features or NoRequests())


def confirmed(name, create=False, features=None, **changes) -> dict:
    first = save(name, create, features=features, **changes)
    assert first["saved"] is False
    return save(name, create, first["confirm"]["expect"], features, **changes)


def remove(name, features=None, seen=None) -> dict:
    return profiles.remove({"name": name}, features or NoRequests(), seen or profiles.look())


# ---------------------------------------------------------------- the generated file
def test_the_content_without_a_key():
    api = pr.check_api({**API, "small_model": "small"})
    assert profiles._text(api) == LITERAL


def test_the_content_with_a_command_and_a_small_window():
    s = profiles.settings_for(pr.check_api({**API, "context": 99999, "key_command": "cat ~/key"}))
    assert s["apiKeyHelper"] == "cat ~/key" and s["env"]["ANTHROPIC_AUTH_TOKEN"] == "" and s["env"]["ANTHROPIC_API_KEY"] == ""
    assert s["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "99999" and "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in s["env"]
    assert s["env"]["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "my-model"
    assert "CLAUDE_CODE_AUTO_COMPACT_WINDOW" in profiles.settings_for(pr.check_api({**API, "context": 100000}))["env"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_only_the_user_can_read_the_file(env):
    old = os.umask(0o002)
    try:
        save("new", create=True, **API)
        assert stat.S_IMODE(profiles.path_of("new").stat().st_mode) == 0o600
        save("new", context=65536)
        assert stat.S_IMODE(profiles.path_of("new").stat().st_mode) == 0o600
    finally:
        os.umask(old)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_atomic_writes_take_a_mode_from_the_start(tmp_path, monkeypatch):
    seen, replace = [], Path.replace
    monkeypatch.setattr(Path, "replace", lambda self, to: (seen.append(stat.S_IMODE(self.stat().st_mode)), replace(self, to))[1])
    old = os.umask(0o002)
    try:
        atomicio.write_text(tmp_path / "a", "x\n", mode=0o600)
        atomicio.write_text(tmp_path / "b", "x\n")
    finally:
        os.umask(old)
    assert seen == [0o600, 0o664] and (tmp_path / "a").read_bytes() == b"x\n"


@pytest.mark.parametrize("link", [False, True])
def test_an_existing_file_is_never_taken_over(env, tmp_path, link):
    path, target = profiles.path_of("new"), tmp_path / "target"
    path.parent.mkdir()
    if link:
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("this Windows account may not create symbolic links")
    else:
        path.write_text("mine", encoding="utf-8")
    before = (chief.HOME / "projects.json").read_bytes()
    with pytest.raises(ValueError) as e:
        save("new", create=True, **API)
    assert str(path) in str(e.value) and "delete it" in str(e.value)
    assert (chief.HOME / "projects.json").read_bytes() == before and not target.exists() and (link or path.read_text() == "mine")


# ---------------------------------------------------------------- start-up
def our(name, **api) -> dict:
    return {"settings": str(profiles.path_of(name)), "api": {**API, **api}}


def test_start_up_completes_generated_files_only(env):
    put, file, manual = env
    put(model_profiles={"old": our("old"), "qwen": {"settings": str(manual), "api": {**API}}})
    profiles.path_of("old").parent.mkdir()
    profiles.path_of("old").write_text('{"env": {"ANTHROPIC_BASE_URL": "http://pc:4000"}}', encoding="utf-8")
    mine, config = manual.read_bytes(), file.read_bytes()
    profiles.rewrite_all()
    assert generated("old") == profiles.settings_for(pr.check_api(API))
    assert manual.read_bytes() == mine and file.read_bytes() == config and not profiles.PROBLEMS


def test_an_invalid_api_does_not_stop_the_start(env):
    put, *_ = env
    put(model_profiles={"bad": our("bad", base_url="http://pc/v1"), "good": our("good")})
    profiles.path_of("bad").parent.mkdir()
    profiles.path_of("bad").write_text("previous", encoding="utf-8")
    profiles.rewrite_all()
    assert profiles.path_of("bad").read_text() == "previous" and generated("good")
    row = next(r for r in profiles.view()["profiles"] if r["name"] == "bad")
    assert row["problems"] == [pr.URL_END.format("http://pc")] and row["kind"] == "generated"


def test_a_file_that_cannot_be_written_stays_as_it_was(env, monkeypatch):
    put, *_ = env
    put(model_profiles={"old": our("old")})
    profiles.path_of("old").parent.mkdir()
    profiles.path_of("old").write_text("previous", encoding="utf-8")

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(profiles.atomicio, "write_text", full)
    profiles.rewrite_all()
    assert profiles.path_of("old").read_text() == "previous"
    assert profiles.PROBLEMS == {"old": profiles.FILE_FAILED.format("No space left on device")}


def test_a_moved_data_folder_gets_its_own_files(env, tmp_path):
    put, file, manual = env
    elsewhere = tmp_path / "old-home" / "profiles"
    elsewhere.mkdir(parents=True)
    (elsewhere / "a.settings.json").write_text("theirs", encoding="utf-8")
    put(model_profiles={"a": {**our("a"), "settings": str(elsewhere / "a.settings.json"), "note": 1}, "qwen": {"settings": str(elsewhere / "qwen.settings.json")}})
    profiles.rewrite_all()
    assert entry("a") == {**our("a"), "note": 1} and generated("a") and chief.model_profiles()["a"]["settings"] == str(profiles.path_of("a"))
    assert entry("qwen")["settings"] == str(elsewhere / "qwen.settings.json") and (elsewhere / "a.settings.json").read_text() == "theirs"


def test_an_unreadable_config_writes_nothing_at_start(env):
    _, file, _ = env
    file.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        profiles.rewrite_all()
    assert not profiles.path_of("x").parent.exists()


# ---------------------------------------------------------------- adding
def test_a_new_profile(env):
    r = save("new", create=True, **API, max_running=2, fallback="qwen", prices={"input": 1, "output": 2})
    assert r == {"saved": True, "health": {"code": 200, "state": "ok"}, "notices": []}
    assert entry("new") == {"settings": str(profiles.path_of("new")), "api": pr.check_api(API), "health": "http://pc:4000/v1/models", "max_running": 2, "fallback": "qwen"}
    assert cfg()["prices"]["new"] == {"input": 1, "output": 2, "cache_write_5m": 1, "cache_write_1h": 1, "cache_read": 1} and cfg()["keep"] == {"me": 1}
    assert "new" in chief.models() and chief.profile_cached("new") is True
    _, cmd, _ = chief.build_command({"slug": "a", "name": "A", "path": ".", "hub": ""}, "task", "auto", "new", (), "x")
    assert cmd[cmd.index("--settings") + 1] == str(profiles.path_of("new"))


@pytest.mark.parametrize("name,changes,why", [
    ("Opus", {}, pr.NAME_BAD), ("opus", {}, pr.NAME_RESERVED), ("qwen", {}, pr.NAME_TAKEN), ("claude-x", {}, pr.NAME_RESERVED), ("con", {}, pr.NAME_RESERVED),
    ("new", {"base_url": "http://u:p@pc"}, pr.SECRET), ("new", {"base_url": "http://pc?x=1"}, pr.URL_EXTRA), ("new", {"base_url": "http://pc/v1/"}, pr.URL_END.format("http://pc")),
    ("new", {"base_url": "pc"}, pr.URL_BAD), ("new", {"model": "sonnet"}, pr.MODEL_REAL), ("new", {"model": ""}, pr.MODEL_BAD), ("new", {"small_model": "a b"}, pr.MODEL_BAD),
    ("new", {"context": 31999}, pr.CONTEXT_BAD), ("new", {"health": "http://pc/?api_key=x"}, pr.HEALTH_SECRET), ("new", {"health": "pc"}, pr.HEALTH_BAD),
    ("new", {"fallback": "nobody"}, pr.FALLBACK_BAD), ("new", {"fallback": "new"}, pr.FALLBACK_LOOP), ("new", {"max_running": 0}, pr.MAX_BAD),
    ("new", {"prices": {"input": 1}}, pr.PRICES_BAD), ("new", {"local": True, "prices": {"input": 1, "output": 1}}, profiles.BOTH), ("new", {"local": 1}, profiles.LOCAL_BAD),
    ("new", {"key_command": KEY}, pr.SECRET), ("new", {"key_command": "echo x"}, pr.COMMAND_ECHO), ("new", {"key_command": "cat ~/.ssh/k"}, pr.COMMAND_DIR),
    ("new", {"key_command": "cat 'x"}, pr.COMMAND_BAD), ("new", {"settings": "/x"}, profiles.UNKNOWN_FIELD.format("settings")), ("new", {"key": "x"}, profiles.UNKNOWN_FIELD.format("key"))])
def test_a_refusal_writes_nothing(env, name, changes, why):
    before, memory = disk(), dict(chief.CFG)
    with pytest.raises(ValueError) as e:
        save(name, create=True, **{**API, **changes})
    assert str(e.value) == why and disk() == before and chief.CFG == memory and not profiles.path_of("x").parent.exists()


def test_a_program_that_is_not_there_is_refused(env, monkeypatch):
    monkeypatch.setattr(profiles.shutil, "which", lambda p: None)
    with pytest.raises(ValueError) as e:
        save("new", create=True, **API, key_command="nothere x")
    assert str(e.value) == pr.COMMAND_MISSING


def test_an_unreadable_file_and_a_malformed_section_are_refused(env):
    put, file, _ = env
    for text, why in (("{broken", "cannot be read"), ('{"model_profiles": ["x"]}', "must be objects"), ('{"prices": ["x"]}', "must be objects")):
        file.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            save("new", create=True, **API)
        assert file.read_text(encoding="utf-8") == text


def test_a_command_needs_the_confirmation_of_what_was_shown(env):
    before, changes = disk(), {**API, "key_command": "cat ~/key"}
    first = save("new", create=True, **changes)
    assert first["saved"] is False and disk() == before
    assert first["confirm"]["reasons"] == [{"code": "command", "url": "http://pc:4000", "command": "cat ~/key"}]
    expect = first["confirm"]["expect"]
    for other in ({"key_command": "cat ~/other"}, {"base_url": "http://elsewhere"}, {"context": 65536}):
        again = save("new", create=True, expect=expect, **{**changes, **other})
        assert again["saved"] is False and again["confirm"]["expect"] != expect and disk() == before
    assert save("new", create=True, expect=expect, **changes)["saved"] is True
    assert generated("new")["apiKeyHelper"] == "cat ~/key"
    assert save("new", context=65536)["saved"] is True                                    # neither the address nor the command changes
    assert save("new", base_url="http://elsewhere")["confirm"]["reasons"][0]["code"] == "command"
    assert save("new", key_command=None)["saved"] is True and generated("new")["env"]["ANTHROPIC_AUTH_TOKEN"] == "no-auth"


@pytest.mark.parametrize("code,state,up", [(200, "ok", True), (401, "auth", True), (403, "auth", True), (404, "missing", True), (302, "other", True), (503, "down", False), (None, "down", False)])
def test_every_health_answer_saves(env, monkeypatch, code, state, up):
    monkeypatch.setattr(chief, "_probe_code", lambda url, timeout=3: code)
    r = save("new", create=True, **API)
    assert r["saved"] is True and r["health"] == {"code": code, "state": state}
    monkeypatch.setattr(chief, "_probe", lambda *a: pytest.fail("the answer was not kept"))
    assert chief.profile_up("new") is up


def test_without_a_health_address_nobody_is_asked(env, monkeypatch):
    monkeypatch.setattr(chief, "_probe_code", lambda *a: pytest.fail("asked"))
    assert save("new", create=True, **API, health="")["health"] == {"code": None, "state": "none"} and "health" not in entry("new")


def test_a_config_that_cannot_be_written_takes_the_new_file_with_it(env, monkeypatch):
    before = disk()

    def fail(new):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(chief, "_write_config", fail)
    with pytest.raises(ValueError, match="nothing was saved"):
        save("new", create=True, **API)
    assert disk() == before and "new" not in chief.models()


def test_costs(env):
    put, *_ = env
    assert save("a", create=True, **API)["notices"] == ["no_price"]
    assert save("a", local=True)["notices"] == [] and entry("a")["local"] is True
    save("a", prices={"input": 1, "output": 2})
    assert "local" not in entry("a") and cfg()["prices"]["a"]["output"] == 2
    save("a", local=True)
    assert entry("a")["local"] is True and "a" not in cfg()["prices"]
    assert save("a", local=False)["notices"] == ["no_price"] and "local" not in entry("a")


# ---------------------------------------------------------------- editing
def test_a_generated_profile_is_edited_and_its_unknown_fields_stay(env):
    put, *_ = env
    put(model_profiles={"a": {**our("a"), "note": {"x": 1}, "max_running": 3}})
    assert save("a", model="other", max_running=None)["saved"] is True
    assert entry("a")["note"] == {"x": 1} and "max_running" not in entry("a") and entry("a")["api"]["model"] == "other"
    assert generated("a")["env"]["ANTHROPIC_MODEL"] == "other" and chief.model_profiles()["a"]["max_running"] is None


def test_the_health_address_follows_the_api_only_while_it_was_its_default(env):
    save("a", create=True, **API)
    assert "health_kept" not in save("a", base_url="http://b/")["notices"] and entry("a")["health"] == "http://b/v1/models"
    save("a", health="http://model/health")
    assert "health_kept" in save("a", base_url="http://c")["notices"] and entry("a")["health"] == "http://model/health"
    save("a", health=None)
    assert "health_kept" not in save("a", base_url="http://d")["notices"] and "health" not in entry("a")


def test_a_generated_file_that_cannot_be_written_brings_the_entry_back(env, monkeypatch):
    save("a", create=True, **API)
    before, memory = disk(), chief.model_profiles()

    def fail(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(profiles, "write_file", fail)
    with pytest.raises(ValueError, match="No space left"):
        save("a", model="other")
    assert disk() == before and chief.model_profiles() == memory


def test_a_manual_file_is_never_opened(env, monkeypatch):
    _, _, manual = env
    mine, real_open, real_os_open = manual.read_bytes(), open, os.open

    def guard(fn):
        def opened(path, *a, **k):
            assert not (isinstance(path, (str, Path)) and Path(path) == manual), "the user's file was opened"
            return fn(path, *a, **k)
        return opened
    monkeypatch.setattr("builtins.open", guard(real_open))
    monkeypatch.setattr("io.open", guard(real_open))
    monkeypatch.setattr(os, "open", guard(real_os_open))
    assert save("qwen", health="http://pc/", fallback="opus", max_running=1, local=None, prices={"input": 1, "output": 1})["saved"] is True
    profiles.rewrite_all()
    assert profiles.view()["profiles"][0]["kind"] == "manual"
    monkeypatch.undo()
    assert manual.read_bytes() == mine
    monkeypatch.setattr(chief, "HOME", manual.parent / "chief-home")
    assert entry("qwen") == {"settings": str(manual), "note": "mine", "health": "http://pc/", "fallback": "opus", "max_running": 1}


def test_a_manual_profile_has_no_api_fields(env):
    with pytest.raises(ValueError, match="unknown field: base_url"):
        save("qwen", base_url="http://pc")


def test_the_path_of_a_manual_profile(env, monkeypatch, tmp_path):
    _, file, _ = env
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert "settings_missing" not in save("qwen", settings="~/qwen.settings.json")["notices"] and entry("qwen")["settings"] == "~/qwen.settings.json"
    before = file.read_bytes()
    for bad, why in (("x.json", pr.PATH_BAD), (str(profiles.path_of("x")), pr.PATH_OURS), (None, pr.PATH_BAD)):
        with pytest.raises(ValueError) as e:
            save("qwen", settings=bad)
        assert str(e.value) == why and file.read_bytes() == before
    assert "settings_missing" in save("qwen", settings=str(tmp_path / "gone.json"))["notices"] and entry("qwen")["settings"].endswith("gone.json")


def test_a_stored_value_the_form_would_refuse_stays_until_it_is_changed(env):
    put, _, manual = env
    put(model_profiles={"qwen": {"settings": str(manual), "health": "http://pc/?chave=abc"}})
    row = profiles.view()["profiles"][0]
    assert row["health"] == f"http://pc/?chave={masking.HIDDEN}"
    save("qwen", max_running=1)
    assert entry("qwen")["health"] == "http://pc/?chave=abc"
    with pytest.raises(ValueError) as e:
        save("qwen", health=row["health"])
    assert str(e.value) == pr.HEALTH_HIDDEN


def test_an_ignored_entry_can_be_corrected(env):
    put, _, manual = env
    put(model_profiles={"rel": {"settings": "x.json", "note": 1}, "bad name; rm": {"settings": str(manual)}, "list": ["x"]})
    assert {r["name"]: r["kind"] for r in profiles.view()["profiles"]} == {"rel": "ignored", "bad name; rm": "ignored", "list": "ignored"}
    with pytest.raises(ValueError) as e:
        save("rel", max_running=1)
    assert str(e.value) == pr.IGNORED_RELATIVE
    save("rel", settings=str(manual))
    save("list", settings=str(manual))
    assert entry("rel") == {"settings": str(manual), "note": 1} and set(chief.model_profiles()) == {"rel", "list"}
    with pytest.raises(ValueError) as e:
        save("bad name; rm", max_running=1)
    assert str(e.value) == pr.IGNORED_NAME


def test_what_changed_meanwhile_is_not_overwritten(env):
    draft = profiles.prepare({"name": "qwen", "changes": {"max_running": 1}})
    env[1].write_text(json.dumps({**cfg(), "model_profiles": {"qwen": {**entry("qwen"), "max_running": 5}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="changed meanwhile"):
        profiles.commit(draft, NoRequests())
    assert entry("qwen")["max_running"] == 5


def test_nothing_to_save_and_unknown_names(env):
    for body, why in (({"name": "qwen", "changes": {}}, "nothing to save"), ({"name": "nobody", "changes": {"local": True}}, "unknown profile"),
                      ({"name": 7}, "unknown profile"), ({"name": "qwen", "changes": {"local": None}, "x": 1}, "unknown field: x")):
        with pytest.raises(ValueError, match=why):
            profiles.prepare(body)


# ---------------------------------------------------------------- workers and waiting phases
def workers(*rows):
    chief._save_workers([{"name": f"w-{i}", "id": i, "project": "A", "profile": p} for i, p in rows])


def session(i, state, status=None):
    return {"id": i, "kind": "background", "state": state, **({"status": status} if status else {})}


STATES = [("working", None, True), ("running", None, True), ("blocked", None, True), ("idle", None, True), ("waiting", None, True), ("working", "idle", True),
          ("done", None, False), ("stopped", None, False), ("failed", None, False), (None, None, False)]


@pytest.mark.parametrize("state,status,counts", STATES)
def test_which_sessions_count_as_live(env, monkeypatch, state, status, counts):
    save("a", create=True, **API)
    workers(("aaaaaa1", "a"), ("aaaaaa2", "qwen"))
    monkeypatch.setattr(chief, "sessions_checked", lambda: [session("aaaaaa2", "working"), *([session("aaaaaa1", state, status)] if state else [])])
    r = save("a", model="other")
    if counts:
        assert [w["id"] for w in r["confirm"]["reasons"][0]["workers"]] == ["aaaaaa1"] and r["confirm"]["reasons"][0]["code"] == "live"
        assert remove("a")["uses"]["workers"][0]["name"] == "w-aaaaaa1"
    else:
        assert r["saved"] is True and remove("a")["removed"] is True


def test_a_live_worker_asks_for_a_second_click_only_when_its_endpoint_changes(env, monkeypatch):
    save("a", create=True, **API)
    workers(("aaaaaa1", "a"))
    monkeypatch.setattr(chief, "sessions_checked", lambda: pytest.fail("asked for nothing"))
    assert save("a", max_running=1)["saved"] is True
    monkeypatch.setattr(chief, "sessions_checked", lambda: [session("aaaaaa1", "working")])
    assert confirmed("a", context=65536)["saved"] is True and generated("a")["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "65536"


def test_not_knowing_who_is_running_is_said(env, monkeypatch):
    save("a", create=True, **API)
    monkeypatch.setattr(chief, "sessions_checked", lambda: None)
    assert save("a", model="other")["confirm"]["reasons"] == [{"code": "live_unknown"}]
    assert confirmed("a", model="other")["saved"] is True


QWEN, LAPTOP = "http://pc:8080/", "http://laptop:8080/"


@pytest.fixture
def requests(env, tmp_path, monkeypatch):
    """The real `Features`, with requests put in its file by hand and nobody allowed to ask a server."""
    put, _, manual = env
    monkeypatch.setattr(chief, "profile_up", lambda *a: pytest.fail("a server was asked"))
    fs, _, _ = world(tmp_path)

    def add(fid, **kw):
        with fs._lock:
            all_ = fs._load()
            all_.append({"id": fid, "project": "A", "title": f"T {fid}", "desc": "x", "model": "opus", "kind": "maintenance", "stage": "plan", "status": WORKING,
                         "history": [], "created": "2026-12-24T10:00:00", "worker_id": "", **kw})
            fs._save(all_)
    return fs, add, put, str(manual)


@pytest.mark.parametrize("kw,uses", [
    ({"model": "qwen"}, True), ({"phase_models": {"build": "qwen"}}, True), ({"queued": {"model": "qwen", "routed": "x"}}, True), ({"queued": {"model": "x", "routed": "qwen"}}, True),
    ({"profile": "qwen"}, True), ({"model": "qwen", "status": FAILED}, True), ({"model": "qwen", "status": AWAITING, "held": True}, True),
    ({"model": "qwen", "status": DONE}, False), ({"model": "qwen", "status": CANCELLED}, False), ({}, False)])
def test_uses_by_requests(requests, kw, uses):
    fs, add, *_ = requests
    add("one", **kw)
    assert fs.profile_uses("qwen") == ([{"id": "one", "title": "T one"}] if uses else [])


def test_a_step_of_the_requests_own_pipeline_counts(requests):
    fs, add, *_ = requests
    add("one")
    steps = json.loads(json.dumps(fs._pipe(fs._load()[0])[0].data))
    next(s for s in steps["steps"] if s.get("phase") == "build")["model"] = "qwen"
    (fs._dir("one")).mkdir(parents=True, exist_ok=True)
    (fs._dir("one") / "pipeline.json").write_text(json.dumps(steps), encoding="utf-8")
    fs._pipes.clear()
    assert [u["id"] for u in fs.profile_uses("qwen")] == ["one"]


@pytest.mark.parametrize("case,request_,chain,fallback,name,found", [
    ("direct", {"model": "a"}, {"a": "b", "b": ""}, True, "a", True),
    ("indirect", {"model": "a"}, {"a": "b", "b": ""}, True, "b", True),
    ("second chain", {"model": "c", "phase_models": {"plan": "a"}}, {"a": "b", "b": "", "c": "d", "d": ""}, True, "d", True),
    ("no second chain without Anthropic", {"model": "c", "phase_models": {"plan": "a"}}, {"a": "b", "b": "", "c": "d", "d": ""}, False, "d", False),
    ("a circle", {"model": "x"}, {"x": "y", "y": "x"}, True, "y", True),
    ("changed on the card", {"phase_models": {"plan": "b"}, "queued": {"stage": "plan", "model": "a", "routed": "a"}}, {"a": "", "b": ""}, True, "a", False),
    ("outside the chain", {"model": "a"}, {"a": "", "z": ""}, True, "z", False)])
def test_waiting_on_follows_the_launch(requests, case, request_, chain, fallback, name, found):
    fs, add, put, manual = requests
    put(model_profiles={n: {"settings": manual, "health": QWEN, "fallback": f} for n, f in chain.items()}, anthropic_fallback=fallback)
    add("one", **{"queued": {"stage": "plan", "model": "a", "routed": "a"}, **request_})
    add("not waiting", model=name)
    assert [r["id"] for r in fs.waiting_on(name)] == (["one"] if found else [])


def test_fallback_change_lists_waiting_requests(requests):
    fs, add, put, manual = requests
    put(model_profiles={"a": {"settings": manual, "health": QWEN, "fallback": ""}, "b": {"settings": manual}})
    add("one", model="a", queued={"stage": "plan", "model": "a", "routed": "a"})
    before = disk()
    with fs.holding():
        first = save("a", features=fs, fallback="b")
    assert first["confirm"]["reasons"] == [{"code": "queue", "requests": [{"id": "one", "title": "T one"}]}] and disk() == before
    add("two", model="a", queued={"stage": "plan", "model": "a", "routed": "a"})
    assert save("a", features=fs, expect=first["confirm"]["expect"], fallback="b")["saved"] is False          # one more is waiting now
    assert confirmed("a", features=fs, fallback="b")["saved"] is True and entry("a")["fallback"] == "b"
    assert save("a", features=fs, max_running=2)["saved"] is True


# ---------------------------------------------------------------- removing
def test_remove_is_refused_for_each_use(env, monkeypatch, requests):
    fs, add, put, manual = requests
    put(model_profiles={"a": {"settings": manual}, "b": {"settings": "relative", "fallback": "a"}}, phase_models={"feature:build": "a", "sanitize": "a", "plan": "opus"})
    (chief.HOME / "pipelines").mkdir()
    (chief.HOME / "pipelines" / "mine.json").write_text(json.dumps({"id": "mine", "name": "My flow", "steps": [{"model": "a"}]}), encoding="utf-8")
    (chief.HOME / "pipelines" / "broken.json").write_text("{", encoding="utf-8")
    add("one", model="a")
    workers(("aaaaaa1", "a"))
    monkeypatch.setattr(chief, "sessions_checked", lambda: [session("aaaaaa1", "blocked")])
    before = disk()
    assert remove("a", fs) == {"removed": False, "uses": {
        "phases": ["feature:build", "sanitize"], "fallbacks": ["b"], "pipelines": ["My flow"], "requests": [{"id": "one", "title": "T one"}],
        "workers": [{"name": "w-aaaaaa1", "id": "aaaaaa1", "state": "blocked"}]}}
    assert disk() == before


@pytest.mark.parametrize("use", ["phases", "fallbacks", "pipelines", "requests", "workers"])
def test_each_use_is_enough_to_refuse(env, monkeypatch, requests, use):
    fs, add, put, manual = requests
    put(model_profiles={"a": {"settings": manual}, "b": {"settings": manual, **({"fallback": "a"} if use == "fallbacks" else {})}},
        phase_models={"build": "a"} if use == "phases" else {})
    if use == "pipelines":
        (chief.HOME / "pipelines").mkdir()
        (chief.HOME / "pipelines" / "mine.json").write_text(json.dumps({"steps": [{"model": "a"}]}), encoding="utf-8")
    if use == "requests":
        add("one", model="a")
    if use == "workers":
        workers(("aaaaaa1", "a"))
        monkeypatch.setattr(chief, "sessions_checked", lambda: [session("aaaaaa1", "working")])
    r = remove("a", fs)
    assert r["removed"] is False and list(r["uses"]) == [use] and "a" in cfg()["model_profiles"]


def test_remove_needs_the_live_workers(env, monkeypatch):
    before = disk()
    monkeypatch.setattr(chief, "sessions_checked", lambda: None)
    with pytest.raises(ValueError) as e:
        remove("qwen")
    assert str(e.value) == profiles.LIVE_UNKNOWN
    monkeypatch.setattr(chief, "sessions_checked", lambda: [])
    seen = profiles.look()
    workers(("aaaaaa1", "qwen"))                             # launched after the sessions were asked about
    with pytest.raises(ValueError) as e:
        remove("qwen", seen=seen)
    assert str(e.value) == profiles.CHANGED and disk() == before


def test_remove_deletes_only_the_generated_file(env):
    put, _, manual = env
    save("a", create=True, **API)
    save("b", create=True, **API)
    assert remove("a") == {"removed": True, "file_left": ""} and not profiles.path_of("a").exists() and profiles.path_of("b").exists()
    mine = manual.read_bytes()
    assert remove("qwen")["removed"] is True and manual.read_bytes() == mine
    got = cfg()
    assert set(got["model_profiles"]) == {"b"} and got["removed_profiles"] == ["a", "qwen"] and "a" not in got.get("prices", {})
    assert got["prices"]["qwen"] == dict.fromkeys(usage.PRICE_FIELDS, 0)                  # it was local: what it did stays free
    assert chief.CFG["removed_profiles"] == ["a", "qwen"] and "a" not in chief.models() and got["keep"] == {"me": 1}
    with pytest.raises(ValueError, match="unknown profile"):
        remove("a")


def test_a_file_that_cannot_be_deleted_is_named(env, monkeypatch):
    save("a", create=True, **API)

    unlink = Path.unlink

    def fail(self, missing_ok=False):
        if self == profiles.path_of("a"):
            raise PermissionError(13, "Permission denied")
        unlink(self, missing_ok)
    monkeypatch.setattr(Path, "unlink", fail)
    assert remove("a") == {"removed": True, "file_left": str(profiles.path_of("a"))} and "a" not in cfg()["model_profiles"]


def test_a_removed_name_leaves_the_menu_and_can_be_made_again(env):
    put, _, manual = env
    put(models=["opus", "qwen"])
    remove("qwen")
    assert cfg()["models"] == ["opus"] and chief.models() == ["opus"]
    r = save("qwen", create=True, **API)
    assert r["notices"] == ["old_costs", "no_price"] and cfg()["removed_profiles"] == [] and "qwen" not in cfg()["prices"]


def test_a_local_profile_made_again_keeps_no_price_and_a_users_own_price_is_not_an_old_zero(env):
    put, _, manual = env
    remove("qwen")
    assert save("qwen", create=True, **API, local=True)["notices"] == []
    zero = dict.fromkeys(usage.PRICE_FIELDS, 0)
    put(model_profiles={}, prices={"free": zero})
    assert save("free", create=True, **API)["notices"] == [] and cfg()["prices"]["free"] == zero        # never removed: the user's own


@pytest.mark.parametrize("name", ["fable", "claude-opus-5-5"])
def test_removing_a_profile_named_like_a_real_model(env, monkeypatch, name):
    put, _, manual = env
    put(model_profiles={name: {"settings": str(manual), "local": True}}, models=["opus", name], phase_models={"build": name})
    assert profiles.view()["profiles"][0]["real"] is True and remove(name)["uses"] == {"phases": ["build"]}
    put(model_profiles={name: {"settings": str(manual), "local": True}}, models=["opus", name])
    assert remove(name)["removed"] is True
    got = cfg()
    assert "removed_profiles" not in got and got["models"] == ["opus", name] and name not in got.get("prices", {})
    project, ran = {"slug": "a", "name": "A", "path": ".", "hub": ""}, []
    monkeypatch.setattr(chief, "load_projects", lambda: [project])

    class R:
        stdout, stderr = "backgrounded · abcdef12", ""
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **k: ran.append(cmd) or R())
    chief.launch_worker("A", "task", name)
    assert ran[0][ran[0].index("--model") + 1] == name


def test_removing_an_ignored_real_model_name(env, requests):
    fs, add, put, manual = requests
    put(model_profiles={"opus": {"settings": manual, "local": True}}, phase_models={"build": "opus"})
    add("one", model="opus")
    assert remove("opus", fs)["removed"] is True
    assert "removed_profiles" not in cfg() and "opus" in chief.models() and "prices" not in cfg()


# ---------------------------------------------------------------- what the section shows
def test_the_view_asks_nobody_and_hides_what_looks_like_a_key(env, monkeypatch):
    put, _, manual = env
    monkeypatch.setattr(chief, "_probe_code", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(chief, "_probe", lambda *a: pytest.fail("asked"))
    put(model_profiles={"a": {**our("a", key_command=f"echo {KEY}"), "health": QWEN}, "qwen": {"settings": str(manual), "health": LAPTOP, "max_running": 0}, "free": {"settings": str(manual)}},
        prices={"qwen": {"input": 1, "x": 2}})
    chief._HEALTH[LAPTOP] = (time.time(), False)
    v = profiles.view()
    a, qwen, free = v["profiles"]
    assert KEY not in json.dumps(v) and a["api"]["key_command"] == "" and a["problems"] == [pr.SECRET]
    assert (a["kind"], a["state"], qwen["kind"], qwen["state"], free["state"]) == ("generated", "unknown", "manual", "down", "none")
    assert qwen["problems"] == [pr.MAX_DROPPED] and qwen["prices"] == {"input": 1} and "api" not in qwen
    assert v["menu"] == ["opus", "sonnet"] and v["broken"] is False and v["anthropic_fallback"] is True and v["home_dir"] == str(profiles.path_of("x").parent)


def test_a_malformed_section_does_not_break_the_screen(env):
    put, *_ = env
    put(model_profiles=["x"], prices="x")
    assert profiles.view()["broken"] is True and profiles.view()["profiles"] == []
