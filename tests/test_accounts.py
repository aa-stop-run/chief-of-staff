"""The list of Claude accounts (one Claude Code config folder each) and which one a launch uses."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import accounts  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, 0)
SOON, LATER = NOW + timedelta(hours=2), NOW + timedelta(days=3)
FIRST = {"name": "Conta 1", "config_dir": None}


def two(tmp_path) -> list:
    return accounts.load({"accounts": [{"name": "Conta 1"}, {"name": "Conta 2", "config_dir": str(tmp_path)}]})


def view(five=10.0, seven=10.0, resets=3600) -> dict:
    return {"connected": True, "age_s": 5, "windows": {
        "five_hour": {"percent": five, "resets_in_s": resets, "expired": False},
        "seven_day": {"percent": seven, "resets_in_s": resets * 2, "expired": False}}}


def notice(until) -> dict:
    return {"kind": "weekly", "auto": False, "resume_at": until and until.isoformat(timespec="seconds"), "text": "limit"}


@pytest.mark.parametrize("cfg", [{}, {"accounts": None}, {"accounts": []}])
def test_absent_config_gives_no_accounts(cfg):
    assert accounts.load(cfg) == [] and accounts.problem(cfg) == ""


def test_two_accounts_are_read_in_order_and_the_home_is_expanded():
    got = accounts.load({"accounts": [{"name": " Conta 1 "}, {"name": "Conta 2", "config_dir": "~/.claude-2"}]})
    assert got == [FIRST, {"name": "Conta 2", "config_dir": Path.home() / ".claude-2"}]


@pytest.mark.parametrize("entries", [
    [{"name": "A"}, {"name": "a", "config_dir": "/x"}],                                  # the same name
    [{"name": "A"}, {"name": "B"}],                                                      # two on the default folder
    [{"name": "A"}, {"name": "B", "config_dir": "rel/ative"}],
    [{"name": "A", "config_dir": "~/one"}, {"name": "B", "config_dir": "~/one"}],        # the same folder twice
    [{"name": ""}], [{"name": "x" * 41}], [{"name": "a\nb"}], [{"name": 3}], ["A"],
    [{"name": "A"}, {"name": "B", "config_dir": 7}],
    [{"name": "A b"}, {"name": "A-b", "config_dir": "~/two"}],                           # their numbers would share one file
    [{"name": "§"}], "x", {"name": "A"}])
def test_invalid_entries_give_no_accounts_and_say_why(entries):
    cfg = {"accounts": entries}
    assert accounts.load(cfg) == [] and accounts.problem(cfg)


def test_the_default_folder_written_out_is_refused():
    """`CLAUDE_CONFIG_DIR=~/.claude` is not the same as no variable: Claude Code then looks for another `.claude.json`."""
    assert accounts.load({"accounts": [{"name": "A", "config_dir": "~/.claude"}]}) == []


def test_env_of_the_default_account_has_no_config_dir():
    base = {"PATH": "p", "CLAUDE_CONFIG_DIR": "/somewhere"}
    assert accounts.env(FIRST, base) == {"PATH": "p"} and base["CLAUDE_CONFIG_DIR"] == "/somewhere"


def test_env_of_the_second_account_sets_its_folder(tmp_path):
    assert accounts.env(two(tmp_path)[1], {"PATH": "p"}) == {"PATH": "p", "CLAUDE_CONFIG_DIR": str(tmp_path)}


def test_env_without_an_account_is_inherited():
    assert accounts.env(None, {"PATH": "p"}) is None


def test_not_blocked_with_room_in_both_windows():
    assert accounts.blocked_until(view(), [], NOW) is None


def test_blocked_by_full_weekly_window():
    assert accounts.blocked_until(view(seven=100.0), [], NOW) == NOW + timedelta(seconds=7200)


def test_an_expired_window_does_not_block():
    v = view(five=100.0)
    v["windows"]["five_hour"].update(expired=True, resets_in_s=0)
    assert accounts.blocked_until(v, [], NOW) is None


def test_a_full_window_without_a_reset_time_does_not_block():
    """Nobody could say when it ends: only a worker's own notice may stop the account then."""
    assert accounts.blocked_until(view(five=100.0, resets=0), [], NOW) is None


def test_blocked_by_a_notice():
    none = {"connected": False, "age_s": None, "windows": {"five_hour": None, "seven_day": None}}
    assert accounts.blocked_until(none, [notice(SOON), None, notice(LATER), notice(None)], NOW) == LATER


def test_past_reset_does_not_block():
    assert accounts.blocked_until(view(), [notice(NOW - timedelta(minutes=1))], NOW) is None


def test_choose_prefers_the_first(tmp_path):
    assert accounts.choose(two(tmp_path), {}, set())["name"] == "Conta 1"


def test_choose_skips_blocked_and_logged_out(tmp_path):
    accs = two(tmp_path)
    assert accounts.choose(accs, {"Conta 1": SOON}, set())["name"] == "Conta 2"
    assert accounts.choose(accs, {"Conta 1": None}, {"Conta 1"})["name"] == "Conta 2"


def test_choose_none_when_all_blocked(tmp_path):
    assert accounts.choose(two(tmp_path), {"Conta 1": SOON, "Conta 2": LATER}, set()) is None
    assert accounts.choose([], {}, set()) is None


def test_when_none_is_free_the_first_to_reset_is_used(tmp_path):
    accs = two(tmp_path)
    assert accounts.soonest(accs, {"Conta 1": LATER, "Conta 2": SOON}, set())["name"] == "Conta 2"
    assert accounts.soonest(accs, {"Conta 1": LATER, "Conta 2": SOON}, {"Conta 2"})["name"] == "Conta 1"
    assert accounts.soonest(accs, {}, {"Conta 1", "Conta 2"})["name"] == "Conta 1"      # nobody is logged in: the first says so itself


def test_the_account_of_a_config_folder(tmp_path):
    accs = two(tmp_path)
    assert accounts.by_folder(accs, "")["name"] == "Conta 1" and accounts.by_folder(accs, None)["name"] == "Conta 1"
    assert accounts.by_folder(accs, str(tmp_path) + "/")["name"] == "Conta 2"
    assert accounts.by_folder(accs, str(tmp_path / "other")) is None
    assert accounts.by_folder(accs, str(Path.home() / ".claude"))["name"] == "Conta 1"


def test_each_account_has_its_own_numbers_file():
    assert accounts.usage_file("Conta 2") == "plan_usage.conta-2.json" and accounts.usage_file("Ação") == "plan_usage.acao.json"


def test_an_unknown_user_in_the_path_refuses_the_list(monkeypatch):
    def unknown(self):
        raise RuntimeError("Could not determine home directory.")
    monkeypatch.setattr(Path, "expanduser", unknown)
    cfg = {"accounts": [{"name": "A"}, {"name": "B", "config_dir": "~nobody/x"}]}
    assert accounts.load(cfg) == [] and "full path" in accounts.problem(cfg)


def test_one_account_must_be_the_normal_one(tmp_path):
    cfg = {"accounts": [{"name": "A", "config_dir": str(tmp_path / "a")}, {"name": "B", "config_dir": str(tmp_path / "b")}]}
    assert accounts.load(cfg) == [] and "no config_dir" in accounts.problem(cfg)


@pytest.mark.parametrize("percent,read_ago_s,kind,blocked", [
    (4, 60, "weekly", False), (4, 60, "session", True), (99, 60, "weekly", True), (4, 7200, "weekly", True), (4, 60, "model", True)])
def test_a_later_reading_outweighs_an_old_notice(percent, read_ago_s, kind, blocked):
    now = datetime(2026, 12, 27, 12, 0)
    view = {"age_s": read_ago_s, "windows": {"seven_day": {"percent": percent, "resets_in_s": 9}, "five_hour": {"percent": 97, "resets_in_s": 9}}}
    notice = {"kind": kind, "at": "2026-12-27T11:00:00", "resume_at": "2026-12-30T17:00:00"}
    assert bool(accounts.blocked_until(view, [notice], now)) is blocked
