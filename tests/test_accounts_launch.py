"""Every `claude` command runs on the right account: launches on the first usable one, the rest on the account of the worker."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import planusage  # noqa: E402
import trust  # noqa: E402
from test_planusage import api_error, log_line  # noqa: E402

LIMIT = "You've hit your weekly limit · resets {:%b %d}, 5pm"
LOGIN = "Login reached its time limit · Please run /login"


class Claude:
    """A fake `claude`: records (arguments, config folder) and answers per account."""

    def __init__(self):
        self.calls, self.logged_out, self.failing, self.agents, self.n = [], set(), set(), {}, 0

    def __call__(self, cmd, **kw):
        env = kw.get("env")
        folder = (env if env is not None else os.environ).get("CLAUDE_CONFIG_DIR", "")
        self.calls.append((cmd[1:3], folder, "env" in kw))
        out, code = "", 0
        if cmd[1:3] == ["auth", "status"]:
            if folder in self.failing:
                raise OSError("no claude")
            out = json.dumps({"loggedIn": folder not in self.logged_out, "email": "someone@example.com"})
        elif cmd[1] == "agents":
            if folder in self.failing:
                return type("R", (), {"stdout": "boom", "stderr": "", "returncode": 1})()
            out = json.dumps(self.agents.get(folder, []))
        elif cmd[1] == "--bg":
            self.n += 1
            out = f"backgrounded · {self.n:08x}"
        return type("R", (), {"stdout": out, "stderr": "", "returncode": code})()

    def folders(self, *start):
        return [f for c, f, _ in self.calls if c[:len(start)] == list(start)]


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Two accounts, one project, a fake claude. The default account's folder is wherever the tests' CLAUDE_CONFIG_DIR says."""
    fake, second = Claude(), tmp_path / "claude-2"
    second.mkdir()
    project = tmp_path / "alfa"
    project.mkdir()
    p = {"name": "Alfa", "slug": "alfa", "path": str(project), "hub": "", "domain": ""}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-1"))
    (tmp_path / "claude-1" / "projects" / "logs").mkdir(parents=True)
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}, {"name": "Conta 2", "config_dir": str(second)}])
    monkeypatch.setitem(chief.CFG, "vault", "")
    monkeypatch.setattr(chief, "vault_enabled", lambda: False)
    monkeypatch.setattr(chief, "load_projects", lambda: [p])
    monkeypatch.setattr(chief.subprocess, "run", fake)
    chief.ACCOUNTS.forget()
    yield fake, str(second), tmp_path, p
    chief.ACCOUNTS.forget()


def log(tmp_path, worker_id, *lines):
    path = tmp_path / "claude-1" / "projects" / "logs" / f"{worker_id}-0000.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def limited(tmp_path, worker_id, days=2):
    now = datetime.now()
    log(tmp_path, worker_id, api_error(now - timedelta(minutes=1), LIMIT.format(now + timedelta(days=days))))
    chief.ACCOUNTS.forget()


def test_launch_uses_the_first_account_and_says_so(env):
    fake, second, tmp_path, _ = env
    w = chief.launch_worker("Alfa", "do it")
    assert fake.folders("--bg") == [""] and w["account"] == "Conta 1" and chief.load_workers()[0]["account"] == "Conta 1"


def test_launch_moves_to_the_second_account_when_a_worker_hit_the_limit(env):
    fake, second, tmp_path, _ = env
    w = chief.launch_worker("Alfa", "do it")
    limited(tmp_path, w["id"])
    assert chief.launch_worker("Alfa", "again")["account"] == "Conta 2"
    assert fake.folders("--bg") == ["", second]


def test_a_limit_on_the_second_account_does_not_touch_the_first(env):
    fake, second, tmp_path, _ = env
    chief.record_worker({"id": "aaaaaaaa", "name": "x", "project": "Alfa", "cwd": "", "account": "Conta 2", "started": datetime.now().isoformat()})
    limited(tmp_path, "aaaaaaaa")
    assert [(s["name"], bool(s["blocked_until"])) for s in chief.accounts_status()] == [("Conta 1", False), ("Conta 2", True)]


def test_a_logged_out_account_is_skipped(env):
    fake, second, *_ = env
    fake.logged_out.add("")
    assert chief.launch_worker("Alfa", "do it")["account"] == "Conta 2"
    assert [s["logged_out"] for s in chief.accounts_status()] == [True, False]


def test_a_failed_login_check_is_not_a_logged_out_account(env):
    fake, *_ = env
    fake.failing.add("")
    assert chief.pick_account()["name"] == "Conta 1"


def test_the_login_is_not_asked_on_every_look(env):
    fake, *_ = env
    for _ in range(3):
        chief.accounts_status(fresh=True)
    assert len(fake.folders("auth", "status")) == 2


def test_nothing_personal_is_kept_from_the_login_check(env):
    assert "example.com" not in json.dumps(chief.accounts_status(), default=str)


def test_a_worker_whose_login_expired_marks_its_account_until_a_new_login(env):
    """`claude auth status` still says «logged in» for a login that has just expired: the worker's own error is the proof."""
    fake, second, tmp_path, _ = env
    w = chief.launch_worker("Alfa", "do it")
    at = datetime.now() - timedelta(minutes=2)
    creds = tmp_path / "claude-1" / ".credentials.json"
    creds.write_text("x", encoding="utf-8")
    os.utime(creds, ((at - timedelta(days=1)).timestamp(),) * 2)
    log(tmp_path, w["id"], api_error(at, LOGIN, error="authentication_failed"))
    chief.ACCOUNTS.forget()
    assert chief.login_lost(w["id"]) and chief.pick_account()["name"] == "Conta 2"
    os.utime(creds)                                                      # the user logged in again
    chief.ACCOUNTS.forget()
    assert chief.pick_account()["name"] == "Conta 1"


def test_when_every_account_is_at_the_limit_the_first_to_reset_is_used(env):
    fake, second, tmp_path, _ = env
    for wid, name, days in (("aaaaaaaa", "Conta 1", 3), ("bbbbbbbb", "Conta 2", 1)):
        chief.record_worker({"id": wid, "name": wid, "project": "Alfa", "cwd": "", "account": name, "started": datetime.now().isoformat()})
        limited(tmp_path, wid, days)
    assert chief.pick_account()["name"] == "Conta 2"
    assert chief.other_account("aaaaaaaa") is None


def test_the_other_account_is_named_only_when_it_can_work(env):
    fake, second, tmp_path, _ = env
    w = chief.launch_worker("Alfa", "do it")
    limited(tmp_path, w["id"])
    assert chief.other_account(w["id"]) == "Conta 2"
    fake.logged_out.add(second)
    chief.ACCOUNTS.forget()
    assert chief.other_account(w["id"]) is None


def test_profile_worker_stays_on_the_default_folder(env, monkeypatch):
    fake, second, tmp_path, _ = env
    settings = tmp_path / "qwen.json"
    settings.write_text("{}", encoding="utf-8")
    monkeypatch.setitem(chief.CFG, "model_profiles", {"qwen": {"settings": str(settings)}})
    fake.logged_out.add("")
    w = chief.launch_worker("Alfa", "do it", "qwen")
    assert fake.folders("--bg") == [""] and "account" not in w


def test_a_limit_of_a_profile_worker_is_not_the_accounts(env):
    fake, second, tmp_path, _ = env
    chief.record_worker({"id": "aaaaaaaa", "name": "x", "project": "Alfa", "cwd": "", "profile": "qwen", "started": datetime.now().isoformat()})
    limited(tmp_path, "aaaaaaaa")
    assert chief.pick_account()["name"] == "Conta 1"


def test_curator_and_sanitizer_follow_the_account(env, monkeypatch):
    fake, second, tmp_path, _ = env
    monkeypatch.setattr(chief, "vault_enabled", lambda: True)
    monkeypatch.setattr(chief, "VAULT", tmp_path)
    fake.logged_out.add("")
    chief.launch_curator("x")
    chief.launch_sanitizer("x", tmp_path / "stage" / "run")
    assert fake.folders("--bg") == [second, second] and [w["account"] for w in chief.load_workers()] == ["Conta 2", "Conta 2"]


def test_stop_and_logs_use_the_workers_account(env):
    fake, second, *_ = env
    fake.logged_out.add("")
    w = chief.launch_worker("Alfa", "do it")
    chief.stop_worker(w["id"])
    chief.worker_terminal(w["id"])
    assert fake.folders("stop") == [second] and fake.folders("logs") == [second]


def test_old_worker_belongs_to_the_normal_account(env):
    fake, *_ = env
    chief.record_worker({"id": "aaaaaaaa", "name": "x", "project": "Alfa", "cwd": ""})
    chief.stop_worker("aaaaaaaa")
    assert fake.folders("stop") == [""]


def test_sessions_are_merged_from_all_accounts(env):
    fake, second, *_ = env
    fake.agents = {"": [{"id": "a", "kind": "background"}], second: [{"id": "b", "kind": "background"}, {"id": "c", "kind": "interactive"}]}
    assert [s["id"] for s in chief.sessions_checked()] == ["a", "b"]


def test_one_failed_listing_gives_none(env):
    fake, second, *_ = env
    fake.agents = {"": [{"id": "a", "kind": "background"}]}
    fake.failing.add(second)
    chief._LAST_AGENTS.clear()
    assert chief.sessions_checked() is None                                     # it never answered: nothing is guessed


def test_an_account_that_stops_answering_does_not_hold_the_other(env):
    fake, second, *_ = env
    chief._LAST_AGENTS.clear()
    fake.agents = {"": [{"id": "a", "kind": "background", "state": "working"}], second: [{"id": "b", "kind": "background", "state": "done"}]}
    chief.sessions_checked()
    fake.failing.add(second)
    fake.agents[""] = [{"id": "a", "kind": "background", "state": "done"}]
    chief.record_worker({"id": "cccccccc", "name": "x", "account": "Conta 2", "started": datetime.now().isoformat(timespec="seconds")})
    assert {s["id"]: s["state"] for s in chief.sessions_checked()} == {"a": "done", "b": "done", "cccccccc": "working"}
    chief._LAST_AGENTS.clear()


def test_trust_is_mirrored_only_when_given_in_the_first(env):
    fake, second, tmp_path, p = env
    fake.logged_out.add("")
    extra = tmp_path / "state" / "one"
    extra.mkdir(parents=True)
    trust.grant(tmp_path / "state")
    chief.launch_worker("Alfa", "do it", extra_dirs=[str(extra)])
    theirs = Path(second) / ".claude.json"
    assert trust.is_trusted(extra, theirs) and not trust.is_trusted(p["path"], theirs)
    trust.grant(p["path"])
    chief.launch_worker("Alfa", "do it")
    assert trust.is_trusted(p["path"], theirs)


def test_the_request_folder_is_trusted_on_the_second_account(env):
    """A diagram's worker starts in its request's folder: only what was accepted in the first account passes to the second."""
    fake, second, tmp_path, p = env
    fake.logged_out.add("")
    folder, theirs = tmp_path / "state" / "features" / "x-1", Path(second) / ".claude.json"
    folder.mkdir(parents=True)
    chief.launch_worker("Alfa", "draw", cwd=str(folder))
    assert not trust.is_trusted(folder, theirs)
    trust.grant(tmp_path / "state")
    chief.launch_worker("Alfa", "draw", cwd=str(folder))
    assert trust.is_trusted(folder, theirs) and not trust.is_trusted(p["path"], theirs)


def test_mirror_covers_a_repository_and_grants_what_was_accepted(tmp_path):
    src, dst = tmp_path / "a.json", tmp_path / "b.json"
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "sub").mkdir()
    trust.grant(repo, src)
    assert trust.mirror([repo / "sub", tmp_path / "never"], src, dst) == [trust.norm(repo)]
    assert trust.mirror([repo / "sub"], src, dst) == []                  # already there: the file is not written again


def test_no_accounts_keeps_todays_calls(env, monkeypatch):
    fake, *_ = env
    monkeypatch.setitem(chief.CFG, "accounts", None)
    chief.ACCOUNTS.forget()
    w = chief.launch_worker("Alfa", "do it")
    chief.sessions_checked()
    chief.stop_worker(w["id"])
    assert "account" not in w and not any(given for *_, given in fake.calls) and not fake.folders("auth")
    assert chief.accounts_status() == [] and chief.pick_account() is None and chief.other_account(w["id"]) is None


def test_the_expired_login_is_read_from_the_log_until_the_session_carries_on(tmp_path):
    at = datetime(2026, 12, 27, 18, 33, 18)
    path = tmp_path / "x.jsonl"
    lost = api_error(at, LOGIN, error="authentication_failed")
    path.write_text(lost, encoding="utf-8")
    assert planusage.login_lost(path) == at and planusage.tail_notice(path) is None
    path.write_text(lost + "\n" + log_line("user", at + timedelta(minutes=5), "go on"), encoding="utf-8")
    assert planusage.login_lost(path) is None
    path.write_text(log_line("user", at, "authentication_failed: please run /login"), encoding="utf-8")
    assert planusage.login_lost(path) is None and planusage.login_lost(tmp_path / "none") is None


# ---- the limits of each account ----
def stamp(monkeypatch, five, folder=None, name=None):
    """What Claude Code's status line does on an account."""
    import io
    t = int(datetime.now().timestamp())
    payload = {"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": t + 3600}, "seven_day": {"used_percentage": 5, "resets_at": t + 86400}}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    if folder is None:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", folder)
    chief.cmd_statusline(type("A", (), {"then": None, "account": name})())


def test_numbers_are_kept_per_account_and_the_folder_says_whose_they_are(env, monkeypatch, capsys):
    fake, second, *_ = env
    stamp(monkeypatch, 30)
    stamp(monkeypatch, 60, folder=second)
    assert capsys.readouterr().out.split("\n")[:2] == ["5h 30% · 7d 5%", "5h 60% · 7d 5%"]
    stamp(monkeypatch, 70, name="Conta 2")                                  # another machine that uses that account says the name
    chief.ACCOUNTS.forget()
    v = chief.plan_view()
    assert [(a["name"], a["windows"]["five_hour"]["percent"], a["active"]) for a in v["accounts"]] == [("Conta 1", 30, True), ("Conta 2", 70, False)]
    assert v["windows"]["five_hour"]["percent"] == 30 and not (chief.STATE / "plan_usage.json").exists()


def test_unknown_account_records_nothing(env, monkeypatch, tmp_path):
    stamp(monkeypatch, 30, name="Nobody")
    stamp(monkeypatch, 30, folder=str(tmp_path / "elsewhere"))
    assert not list(chief.STATE.glob("plan_usage*"))
    monkeypatch.setitem(chief.CFG, "accounts", None)
    stamp(monkeypatch, 30, name="Conta 2")
    assert not list(chief.STATE.glob("plan_usage*"))


def test_a_full_window_moves_the_launches_to_the_other_account(env, monkeypatch):
    stamp(monkeypatch, 100)
    chief.ACCOUNTS.forget()
    v = chief.plan_view()
    assert chief.pick_account()["name"] == "Conta 2" and [a["active"] for a in v["accounts"]] == [False, True]
    assert 3500 < v["accounts"][0]["blocked_in_s"] <= 3600


def test_a_limit_notice_shows_without_numbers(env):
    fake, second, tmp_path, _ = env
    w = chief.launch_worker("Alfa", "do it")
    limited(tmp_path, w["id"])
    first = chief.plan_view()["accounts"][0]
    assert first["blocked_in_s"] > 3600 and first["connected"] is False


def test_the_command_that_opens_a_session_sets_its_account(env, monkeypatch):
    fake, second, *_ = env
    fake.logged_out.add("")
    w = chief.launch_worker("Alfa", "do it")
    old = {"id": "aaaaaaaa", "name": "x", "project": "Alfa", "cwd": "", "started": datetime.now().isoformat()}
    chief.record_worker(old)
    got = chief.attach_commands([w["id"], "aaaaaaaa"])
    assert list(got) == [w["id"]] and got[w["id"]].endswith(f"claude attach {w['id']}") and second in got[w["id"]] and "CLAUDE_CONFIG_DIR" in got[w["id"]]
    monkeypatch.setitem(chief.CFG, "accounts", None)
    assert chief.attach_commands([w["id"]]) == {}


# ---- asking Claude Code for each account's numbers (background workers have no status line) ----
USAGE = ("You are currently using your subscription to power your Claude Code usage\n\nCurrent session: {five}% used · resets {r5} (UTC)\n"
         "Current week (all models): {seven}% used · resets {r7} (UTC)\nCurrent week (Opus): 99% used\n\nWhat's contributing\n  81% of your usage was")


def test_the_usage_text_is_read():
    now = datetime(2026, 12, 27, 19, 0, tzinfo=timezone.utc)
    got = planusage.parse_usage(USAGE.format(five=85, r5="Dec 27, 7:20pm", seven=39, r7="Jan 2, 1am"), now)["rate_limits"]
    assert got["five_hour"] == {"used_percentage": 85, "resets_at": int(datetime(2026, 12, 27, 19, 20, tzinfo=timezone.utc).timestamp())}
    assert got["seven_day"] == {"used_percentage": 39, "resets_at": int(datetime(2027, 1, 2, 1, 0, tzinfo=timezone.utc).timestamp())}
    one = planusage.parse_usage("Current session: 0% used\nCurrent week (all models): 100% used · resets 5pm (UTC)", now)["rate_limits"]
    assert one["five_hour"] == {"used_percentage": 0, "resets_at": None}
    assert one["seven_day"]["resets_at"] == int(datetime(2026, 12, 28, 17, 0, tzinfo=timezone.utc).timestamp())
    year = planusage.parse_usage("Current week (all models): 100% used · day 4 of 7 · resets Jan 4, 2027, 1am (UTC)", now)["rate_limits"]
    assert year["seven_day"] == {"used_percentage": 100, "resets_at": int(datetime(2027, 1, 4, 1, 0, tzinfo=timezone.utc).timestamp())}
    late = planusage.parse_usage("Current session: 9% used · resets Dec 31, 11:59pm (UTC)", datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc))
    assert late["rate_limits"]["five_hour"]["resets_at"] == int(datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc).timestamp())
    assert planusage.parse_usage("Not logged in · Please run /login", now) is None and planusage.parse_usage(None, now) is None


def test_each_account_is_asked_and_its_numbers_kept(env, monkeypatch):
    fake, second, *_ = env
    asked = []

    def run(cmd, account, **kw):
        asked.append((cmd, account["name"]))
        if account["name"] == "Conta 2":
            raise chief.subprocess.TimeoutExpired(cmd, 1)
        return type("R", (), {"returncode": 0, "stderr": "", "stdout": json.dumps({"result": USAGE.format(five=12, r5="Jan 1, 1am", seven=100, r7="Jan 2, 1am")})})()
    monkeypatch.setattr(chief, "_claude", run)
    chief.refresh_usage()
    assert [n for _, n in asked] == ["Conta 1", "Conta 2"]
    assert asked[0][0][:3] == ["claude", "-p", "/usage"] and "--no-session-persistence" in asked[0][0]
    assert chief.account_view("Conta 1")["windows"]["seven_day"]["percent"] == 100
    assert chief.account_view("Conta 2")["connected"] is False                    # no answer: what was known stays as it was


def test_without_accounts_nothing_is_asked(env, monkeypatch):
    monkeypatch.setitem(chief.CFG, "accounts", None)
    monkeypatch.setattr(chief, "_claude", lambda *a, **k: pytest.fail("asked"))
    chief.refresh_usage()
