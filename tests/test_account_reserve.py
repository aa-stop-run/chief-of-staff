"""An account the user keeps something of (`max_week_percent`): at that share of the week the Chief's workers leave it."""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import accounts  # noqa: E402
import chief  # noqa: E402
import planusage  # noqa: E402
from test_account_switch import card, env as switching, events  # noqa: E402,F401
from test_accounts import NOW, view  # noqa: E402
from test_accounts_launch import env, limited  # noqa: E402,F401
from test_limit_pause import RESET  # noqa: E402
from test_page_accounts import acc  # noqa: E402
from test_page_api_retry import cut  # noqa: E402
from test_page_mobile import SRC, call, node  # noqa: E402

KEEP = {"name": "Conta 1", "config_dir": None, "max_week": 95}


# ---- the rule ----
@pytest.mark.parametrize("percent,reserved", [(94.9, False), (95.0, True), (100.0, True)])
def test_the_account_is_reserved_from_that_percentage(percent, reserved):
    want = NOW + timedelta(seconds=7200) if reserved else None
    assert accounts.reserved_until(KEEP, view(seven=percent), NOW) == want


def test_only_the_week_counts_and_only_where_it_is_asked():
    assert accounts.reserved_until(KEEP, view(five=99.0), NOW) is None
    assert accounts.reserved_until({"name": "Conta 2", "config_dir": None}, view(seven=99.0), NOW) is None


def test_a_new_week_frees_it_and_an_unknown_end_does_not():
    v = view(seven=97.0)
    v["windows"]["seven_day"].update(resets_in_s=0)
    assert accounts.reserved_until(KEEP, v, NOW) > NOW                                  # looked at again when the numbers change
    v["windows"]["seven_day"].update(expired=True, percent=0.0)
    assert accounts.reserved_until(KEEP, v, NOW) is None
    assert accounts.reserved_until(KEEP, {"windows": {"seven_day": None}}, NOW) is None


def test_the_setting_is_read_and_a_bad_one_is_refused():
    assert accounts.load({"accounts": [{"name": "Conta 1", "max_week_percent": 95}]}) == [KEEP]
    for bad in (0, 101, "95", True, 95.5):
        cfg = {"accounts": [{"name": "Conta 1", "max_week_percent": bad}]}
        assert accounts.load(cfg) == [] and "max_week_percent" in accounts.problem(cfg)


# ---- launches ----
def used(name, percent):
    until = int((datetime.now() + timedelta(days=3)).timestamp())
    planusage.record_statusline({"rate_limits": {"seven_day": {"used_percentage": percent, "resets_at": until}}}, chief.STATE / accounts.usage_file(name))
    chief.ACCOUNTS.forget()


@pytest.fixture
def keep(env, monkeypatch):  # noqa: F811
    fake, second, tmp_path, _ = env
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1", "max_week_percent": 95}, {"name": "Conta 2", "config_dir": second}])
    files = [chief.STATE / accounts.usage_file(n) for n in ("Conta 1", "Conta 2")]
    yield fake, second, tmp_path
    for f in files:
        f.unlink(missing_ok=True)


def test_below_it_nothing_changes(keep):
    used("Conta 1", 94)
    assert chief.launch_worker("Alfa", "do it")["account"] == "Conta 1"


def test_new_workers_go_to_the_other_account(keep):
    used("Conta 1", 95)
    assert chief.launch_worker("Alfa", "do it")["account"] == "Conta 2"
    assert [(s["name"], s["reserved"]) for s in chief.accounts_status()] == [("Conta 1", True), ("Conta 2", False)]


def test_with_the_other_at_its_limit_the_reserve_is_still_not_used(keep):
    fake, second, tmp_path = keep
    chief.record_worker({"id": "aaaaaaaa", "name": "x", "project": "Alfa", "cwd": "", "account": "Conta 2", "started": datetime.now().isoformat()})
    limited(tmp_path, "aaaaaaaa", days=5)                                               # it ends later than the reserve does
    used("Conta 1", 96)
    assert chief.launch_worker("Alfa", "do it")["account"] == "Conta 2" and not chief.account_free()


def test_nothing_starts_when_only_the_reserve_is_left(keep, monkeypatch):
    fake, *_ = keep
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1", "max_week_percent": 95}])
    used("Conta 1", 96)
    with pytest.raises(RuntimeError, match="kept for you"):
        chief.launch_worker("Alfa", "do it")
    assert not chief.can_launch("opus")
    assert fake.folders("--bg") == [] and chief.plan_view()["accounts"][0]["reserved"]   # the dashboard still shows it


def test_which_workers_have_to_leave(keep):
    w = chief.launch_worker("Alfa", "do it")
    assert chief.leave_account(w["id"]) is None
    used("Conta 1", 95)
    assert chief.leave_account(w["id"]) == "Conta 2"
    moved = chief.launch_worker("Alfa", "again")
    assert chief.leave_account(moved["id"]) is None and chief.leave_account("ffffffff") is None


def test_a_model_profile_worker_stays(keep):
    chief.record_worker({"id": "bbbbbbbb", "name": "x", "project": "Alfa", "cwd": "", "profile": "qwen"})
    used("Conta 1", 99)
    assert chief.leave_account("bbbbbbbb") is None


# ---- workers already running ----
@pytest.fixture
def leaving(switching):  # noqa: F811
    fs, fake, limits, root, acc_ = switching
    acc_.leave = lambda wid: "Conta 2" if wid == "w1" else None
    return fs, fake, limits, root, acc_


def test_a_running_worker_moves_to_the_other_account(leaving):
    fs, fake, _, _, acc_ = leaving
    f = fs.create("Alfa", "Login", "x", None)
    assert fs.switch_accounts() == [f["id"]]
    c = card(fs, f)
    assert acc_.ended == ["w1"] and c["worker_id"] == "w2" and c["status"] == "working"
    assert any(e == "switched account" and "kept for you" in n for e, n in events(c))
    assert fs.switch_accounts() == []


def test_one_that_waits_for_the_user_is_left_alone(leaving):
    fs, fake, _, _, acc_ = leaving
    fs.create("Alfa", "Login", "x", None)
    fs._is_busy = lambda wid: False
    assert fs.switch_accounts() == [] and not acc_.ended


def test_a_result_already_written_is_not_done_again(leaving):
    fs, fake, _, root, acc_ = leaving
    f = fs.create("Alfa", "Login", "x", None)
    d = root / "features" / f["id"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "spec.md").write_text("# ok", encoding="utf-8")                                # written, and the worker is still busy
    assert fs.switch_accounts() == [] and not acc_.ended
    (d / "spec.md").unlink()
    end = acc_.end

    def writes_and_ends(wid):
        (d / "spec.md").write_text("# ok", encoding="utf-8")
        return end(wid)

    acc_.end = writes_and_ends                                                          # written while it was being ended
    assert fs.switch_accounts() == [] and len(fake.calls) == 1 and card(fs, f)["status"] == "awaiting"


def test_an_end_that_is_not_confirmed_is_tried_again(leaving):
    fs, fake, _, _, acc_ = leaving
    f = fs.create("Alfa", "Login", "x", None)
    acc_.stubborn = True
    assert fs.switch_accounts() == []
    fake.active.discard("w1")                                                           # it did end, but nobody could tell
    assert card(fs, f)["status"] == "failed"
    acc_.stubborn = False
    assert fs.switch_accounts() == [f["id"]]
    c = card(fs, f)
    assert c["status"] == "working" and c["worker_id"] == "w2" and "leaving" not in c


def test_only_the_reserve_moves_when_restarts_are_off(leaving):
    fs, fake, limits, _, acc_ = leaving
    a, b = fs.create("Alfa", "One", "x", None), fs.create("Alfa", "Two", "x", None)
    limits.hit("w2")
    card(fs, b)
    assert fs.switch_accounts(only_reserve=True) == [a["id"]] and acc_.ended == ["w1"]


def test_the_other_account_at_its_limit_does_not_send_it_back_and_forth(leaving):
    fs, fake, limits, _, acc_ = leaving
    f = fs.create("Alfa", "Login", "x", None)
    fs.switch_accounts()
    limits.hit("w2")
    acc_.free = None
    for _ in range(5):
        card(fs, f)
        assert fs.switch_accounts() == []
    assert len(fake.calls) == 2 and "paused" in card(fs, f)


def test_a_paused_request_waits_while_only_the_reserve_is_left(leaving):
    fs, fake, limits, _, acc_ = leaving
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    acc_.ready = lambda model: False
    late = RESET + timedelta(hours=1)
    assert fs.auto_resume(late) == [] and "paused" in card(fs, f)
    acc_.ready = lambda model: True
    assert fs.auto_resume(late) == [f["id"]]


def test_a_promotion_is_never_interrupted(leaving):
    fs, fake, _, _, acc_ = leaving
    fs.create("Alfa", "Out", "x", None, kind="release")
    data = fs._load()
    data[0].update(stage="review", step="review")
    fs._save(data)
    assert fs.switch_accounts() == [] and not acc_.ended


# ---- what is shown ----
@node
def test_the_settings_have_a_field_per_account():
    code = "\n".join(["const esc=s=>String(s).replace(/</g,'&lt;'),tt=s=>s;", cut("const acctWeekHtml=", "</p>`;") + "</p>`;",
                      "console.log(JSON.stringify([acctWeekHtml([]),acctWeekHtml([{name:'Conta 1',max_week:95},{name:'<b>',max_week:null}])]))"])
    out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert out.returncode == 0, out.stderr
    none, html = json.loads(out.stdout)
    assert none == "" and 'value="95"' in html and 'data-name="Conta 1"' in html and 'value=""' in html and "<b>" not in html
    assert 'setAct("account_week",{name,percent:' in SRC


@node
def test_the_dashboard_says_it_is_kept():
    said = call(f"accountWords({json.dumps(acc(blocked_in_s=7200, reserved=True, max_week=95))},(s,v)=>s.replace('{{t}}',v&&v.t).replace('{{n}}',v&&v.n),s=>Math.round(s/3600)+'h')")
    assert said == "kept for you from 95% of the week, resets in 2h"


def test_the_command_line_says_it_is_kept(keep, capsys):
    used("Conta 1", 95)
    chief.cmd_accounts(type("A", (), {"action": "show", "name": None})())
    assert "Conta 1: kept for you from 95% of the week" in capsys.readouterr().out
