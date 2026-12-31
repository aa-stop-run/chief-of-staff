"""The rules of a model profile (scripts/profilerules.py): what the form refuses and what a reading of projects.json drops."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import profilerules as pr  # noqa: E402

DIRS = (".ssh", ".aws", ".gnupg", ".kube")
KEY = "sk-abcdefghijklmnopqrstuvwx"


def api(**kw):
    return {"base_url": "http://pc:4000", "model": "my-model", "context": 131072, **kw}


def refused(fn, *a, **k) -> str:
    with pytest.raises(ValueError) as e:
        fn(*a, **k)
    return str(e.value)


# ---------------------------------------------------------------- the name
@pytest.mark.parametrize("name,why", [
    ("Opus", pr.NAME_BAD), ("opus", pr.NAME_RESERVED), ("fable", pr.NAME_RESERVED), ("opusplan", pr.NAME_RESERVED), ("inherit", pr.NAME_RESERVED),
    ("claude-x", pr.NAME_RESERVED), ("claudette", pr.NAME_RESERVED), ("local.claude-x", pr.NAME_RESERVED), ("con.x", pr.NAME_RESERVED), ("nul", pr.NAME_RESERVED),
    ("a.", pr.NAME_BAD), ("a" * 41, pr.NAME_BAD), ("", pr.NAME_BAD), (None, pr.NAME_BAD), ("../x", pr.NAME_BAD), ("a b", pr.NAME_BAD), ("a\n", pr.NAME_BAD),
    ("qwen", pr.NAME_TAKEN), ("big", pr.NAME_TAKEN), ("glm", pr.NAME_TAKEN)])
def test_a_name_is_refused(name, why):
    assert refused(pr.check_name, name, ["qwen", "BIG"], ["glm"], {"con", "nul"}) == why


@pytest.mark.parametrize("name", ["qwen2", "a", "a" * 40, "my_model-3.5", "7b"])
def test_a_good_name(name):
    pr.check_name(name, ["qwen"], ["opus"], {"con"})


@pytest.mark.parametrize("name,real", [("Fable", True), ("opus[1m]", True), ("anthropic/claude-x", True), ("us.anthropic.claude-x", True), ("claude-opus-5-5", True),
                                       ("default", True), ("qwen", False), ("meu-claude", False)])
def test_is_real_model(name, real):
    assert pr.is_real_model(name) is real


# ---------------------------------------------------------------- the endpoint
@pytest.mark.parametrize("url,why", [
    *((f"http://pc:4000{end}", pr.URL_END.format("http://pc:4000")) for end in ("/v1", "/v1/", "/v1/messages", "/v1/models", "/V1", "/v1/messages//")),
    ("http://pc/x/v1", pr.URL_END.format("http://pc/x")),
    ("http://user:pw@pc", pr.SECRET), ("http://user@pc", pr.URL_EXTRA), ("http://pc?a=b", pr.URL_EXTRA), ("http://pc/?", pr.URL_EXTRA), ("http://pc/#x", pr.URL_EXTRA),
    ("ftp://pc", pr.URL_BAD), ("pc:4000", pr.URL_BAD), ("http://", pr.URL_BAD), ("http:///x", pr.URL_BAD), ("http://pc:99999", pr.URL_BAD), ("http://a b", pr.URL_BAD),
    ("http://pc\n", pr.URL_BAD), ("http://[::1", pr.URL_BAD), (7, pr.URL_BAD), ("", pr.URL_BAD), ("http://pc/" + KEY, pr.SECRET)])
def test_an_address_is_refused(url, why):
    assert refused(pr.check_api, api(base_url=url)) == why


@pytest.mark.parametrize("url,clean", [("http://pc:4000/", "http://pc:4000"), ("https://h/anthropic//", "https://h/anthropic"), ("http://[::1]:8080", "http://[::1]:8080")])
def test_a_good_address_loses_only_its_last_slashes(url, clean):
    assert pr.check_api(api(base_url=url)) == {"base_url": clean, "model": "my-model", "small_model": "", "context": 131072, "key_command": ""}


@pytest.mark.parametrize("field", ["model", "small_model"])
@pytest.mark.parametrize("value,why", [("claude-x", "MODEL_REAL"), ("my-Claude", "MODEL_REAL"), ("sonnet", "MODEL_REAL"), ("x[1m]", "MODEL_REAL"), ("a b", "MODEL_BAD"),
                                       ("a\nb", "MODEL_BAD"), ("a\x00", "MODEL_BAD"), ("a\u202eb", "MODEL_BAD"), (7, "MODEL_BAD"), (KEY, "SECRET")])
def test_a_model_is_refused(field, value, why):
    assert refused(pr.check_api, api(**{field: value})) == getattr(pr, why)


def test_the_model_is_required_and_the_small_one_is_not():
    assert refused(pr.check_api, api(model="")) == pr.MODEL_BAD
    assert pr.check_api(api(model="Qwen/Qwen3:32b", small_model=None))["small_model"] == ""


@pytest.mark.parametrize("value", [31999, True, "32000", None, 32000.0, 10**9])
def test_a_context_is_refused(value):
    assert refused(pr.check_api, api(context=value)) == pr.CONTEXT_BAD


def test_the_smallest_context():
    assert pr.check_api(api(context=32000))["context"] == 32000


def test_an_api_that_is_not_an_object():
    assert refused(pr.check_api, ["x"]) == pr.API_BAD


# ---------------------------------------------------------------- health, fallback, slots, prices
@pytest.mark.parametrize("url,why", [
    ("http://pc/v1/models?api_key=x", "HEALTH_SECRET"), ("http://pc/?TOKEN=x", "HEALTH_SECRET"), ("http://pc/?chave=x", "HEALTH_SECRET"), ("http://u:p@pc/", "SECRET"),
    ("http://u@pc/", "HEALTH_BAD"), ("pc", "HEALTH_BAD"), (3, "HEALTH_BAD"), ("http://pc/?a=[removed]", "HEALTH_HIDDEN")])
def test_a_health_address_is_refused(url, why):
    assert refused(pr.check_health, url) == getattr(pr, why)


def test_good_health_addresses():
    assert pr.check_health(" http://pc/health?full=1 ") == "http://pc/health?full=1" and pr.check_health("") == "" and pr.check_health(None) == ""


def test_fallback():
    s = {"settings": str(Path("/x").absolute())}
    raw = {"a": {**s, "fallback": "b"}, "b": s, "c": {**s, "fallback": "d"}, "d": {**s, "fallback": "c"}, "bad": {"settings": "rel"}}
    ok = lambda name, fb: pr.check_fallback(name, fb, raw, ["opus"])   # noqa: E731
    assert ok("a", "b") == "b" and ok("a", "") == "" and ok("a", None) == "" and ok("a", "opus") == "opus"
    assert ok("a", "c") == "c"                                       # a loop this profile is not part of is not its problem
    assert refused(ok, "b", "a") == pr.FALLBACK_LOOP and refused(ok, "a", "a") == pr.FALLBACK_LOOP
    for x in ("nobody", 7, "bad"):
        assert refused(ok, "a", x) == pr.FALLBACK_BAD


@pytest.mark.parametrize("value", [0, -1, True, "2", 1.5])
def test_slots_are_refused(value):
    assert refused(pr.check_max_running, value) == pr.MAX_BAD


def test_good_slots():
    assert pr.check_max_running(None) is None and pr.check_max_running(3) == 3


@pytest.mark.parametrize("p", [{"input": float("nan"), "output": 1}, {"input": float("inf"), "output": 1}, {"input": -1, "output": 1}, {"input": 1}, {"output": 1},
                               {"input": True, "output": 1}, {"input": "1", "output": 1}, {"input": 1, "output": 1, "x": 1}, [1], {"input": 10**400, "output": 1}])
def test_prices_are_refused(p):
    assert refused(pr.check_prices, p) == pr.PRICES_BAD


def test_the_cache_prices_follow_the_input():
    assert pr.check_prices({"input": 2, "output": 8, "cache_read": 0.5, "cache_write_5m": None}) == {
        "input": 2, "output": 8, "cache_write_5m": 2, "cache_write_1h": 2, "cache_read": 0.5}


# ---------------------------------------------------------------- the path of a manual profile
def test_settings_paths(tmp_path):
    good = lambda p: pr.check_settings_path(p, tmp_path)   # noqa: E731
    assert good("~/x.json") == "~/x.json" and good(f" {tmp_path / 'x.json'} ") == str(tmp_path / "x.json")
    for bad in ("x.json", "", None, "/a\n/b"):
        assert refused(good, bad) == pr.PATH_BAD
    for inside in (tmp_path / "profiles" / "x.settings.json", tmp_path / "a" / ".." / "profiles" / "x"):
        assert refused(good, str(inside)) == pr.PATH_OURS


# ---------------------------------------------------------------- the command that prints the key
def which(program):
    return "/bin/" + program if program in ("cat", "pass", "op", "bw", "vault", "gcloud", "aws", "curl", "tool", "echo", "printf", "sh") else None


@pytest.mark.parametrize("cmd", ["cat ~/.config/litellm/key", "pass show litellm", "op read op://x/y", "bw get password x", "vault kv get -field=token x",
                                 "gcloud secrets versions access latest --secret litellm", "aws secretsmanager get-secret-value --secret-id litellm", "tool --password abc"])
def test_good_commands(cmd):
    pr.check_command(cmd, DIRS, which)


@pytest.mark.parametrize("cmd,why", [
    (KEY, "SECRET"), (f"echo {KEY}", "SECRET"), ("curl http://user:abc@h/k", "SECRET"), ("cat -----BEGIN PRIVATE KEY-----", "SECRET"),
    ("echo abc", "COMMAND_ECHO"), ("/usr/bin/printf abc", "COMMAND_ECHO"), ("cat ~/.ssh/id_rsa", "COMMAND_DIR"), ("cat '/home/x/.AWS/credentials'", "COMMAND_DIR"),
    ("cat ~/.kube", "COMMAND_DIR"), ("c0ffee0123456789abcdef", "COMMAND_MISSING"), ("cat a\ncat b", "COMMAND_BAD"), ("cat 'x", "COMMAND_BAD"), ("x" * 401, "COMMAND_BAD"),
    (7, "COMMAND_BAD"), ("''", "COMMAND_BAD")])
def test_bad_commands(cmd, why):
    message = refused(pr.check_command, cmd, DIRS, which)
    assert message == getattr(pr, why) and str(cmd) not in message


def test_the_program_may_be_a_path_under_the_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    asked = []
    pr.check_command("~/bin/key --now", DIRS, lambda p: asked.append(p) or p)
    assert [Path(p) for p in asked] == [tmp_path / "bin" / "key"]


def test_windows_knows_type(monkeypatch):
    monkeypatch.setattr(pr, "WINDOWS", True)
    pr.check_command(r"type C:\keys\litellm.txt", DIRS, lambda p: None)
    assert refused(pr.check_command, r"type C:\Users\x\.ssh\id", DIRS, lambda p: None) == pr.COMMAND_DIR


def test_the_command_of_an_api_is_checked_without_looking_for_the_program():
    assert pr.check_api(api(key_command=" nothere x "))["key_command"] == "nothere x"
    assert refused(pr.check_api, api(key_command=f"echo {KEY}")) == pr.SECRET


# ---------------------------------------------------------------- reading projects.json
S = str(Path("/x/qwen.settings.json").absolute())        # with its drive on Windows, where «/x» alone is not a full path


@pytest.mark.parametrize("name,raw,clean,problems", [
    ("qwen", {"settings": S, "local": True, "max_running": 1}, {"settings": S, "local": True, "max_running": 1}, []),
    ("big", {"settings": S, "max_running": 0}, {"settings": S, "local": False, "max_running": None}, ["MAX_DROPPED"]),
    ("h", {"settings": S, "health": " http://pc/ ", "fallback": ""}, {"settings": S, "local": False, "max_running": None, "health": "http://pc/", "fallback": ""}, []),
    ("h", {"settings": S, "health": "pc", "fallback": "a b"}, {"settings": S, "local": False, "max_running": None}, ["HEALTH_DROPPED", "FALLBACK_DROPPED"]),
    ("h", {"settings": S, "health": "http://pc/?chave=x"}, {"settings": S, "local": False, "max_running": None, "health": "http://pc/?chave=x"}, []),
    ("bad name; rm", {"settings": S}, None, ["IGNORED_NAME"]), ("opus", {"settings": S}, None, ["IGNORED_NAME"]), ("list", ["x"], None, ["IGNORED_OBJECT"]),
    ("n", {"local": True}, None, ["IGNORED_SETTINGS"]), ("n", {"settings": "a\nb"}, None, ["IGNORED_SETTINGS"]), ("r", {"settings": "qwen.json"}, None, ["IGNORED_RELATIVE"]),
    ("Org/Model:x", {"settings": S}, {"settings": S, "local": False, "max_running": None}, [])])
def test_read_entry_matches_todays_model_profiles(name, raw, clean, problems):
    assert pr.read_entry(name, raw) == (clean, [getattr(pr, p) for p in problems])


def test_a_generated_profile_is_one_the_chief_wrote(tmp_path):
    ours = str(tmp_path / "profiles" / "qwen.settings.json")
    assert pr.is_generated("qwen", {"api": {}, "settings": ours}, tmp_path) is True
    for name, raw in (("qwen", {"settings": ours}), ("qwen", {"api": {}, "settings": "/other/qwen.settings.json"}), ("other", {"api": {}, "settings": ours}),
                      ("Qwen", {"api": {}, "settings": str(tmp_path / "profiles" / "Qwen.settings.json")}), ("qwen", ["x"]), ("qwen", {"api": {}, "settings": 7})):
        assert pr.is_generated(name, raw, tmp_path) is False


def test_every_message_is_listed_once():
    texts = [v for k, v in vars(pr).items() if k.isupper() and isinstance(v, str) and " " in v]
    assert sorted(texts) == sorted(pr.MESSAGES)
