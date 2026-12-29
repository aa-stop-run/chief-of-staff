"""What keeps the tokens down: the map never asks twice about a pair that has no label, only serious findings send a concept or a plan
back, the curation takes an effort, and a phase cut by a usage limit goes on in its own session instead of starting again."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import features  # noqa: E402
import modelsettings as ms  # noqa: E402
from features import Features  # noqa: E402
from test_accounts_launch import LIMIT  # noqa: E402
from test_accounts_launch import env as two_accounts  # noqa: E402,F401
from test_auto_review import TESTS_OK, Fake, FakeCommit, feature_in_build, finish_stage  # noqa: E402
from test_findings_always_go_back import SUBS, at_check, check  # noqa: E402
from test_limit_pause import AFTER, Limits  # noqa: E402
from test_mapsync import env as map_env  # noqa: E402,F401
from test_planusage import api_error  # noqa: E402
from test_mapsync import label, note  # noqa: E402


# ---- the map
def test_a_pair_without_a_label_is_not_asked_again_by_itself(map_env):
    env = map_env
    env.m.tick()
    env.finish([label()])                                    # the other pair was left out: its sentences do not say the relation
    for _ in range(3):
        env.t += 4000
        env.m.tick()
    assert len(env.launched) == 1 and env.m.status()["last"]["ok"]


def test_it_is_asked_again_when_its_sentences_change_or_with_the_button(map_env):
    env = map_env
    env.m.tick()
    env.finish([label()])
    note(env.vault / "Projetos" / "Operacao Escola.md", "Escola, usa a API do [[Personal Assistant]].", "dominio: pessoal\n")
    env.t += 4000
    env.m.tick()
    assert len(env.launched) == 2
    env.finish([])
    assert env.m.start(force=True)["launched"] is True


def test_a_run_that_failed_does_not_mark_its_pairs(map_env):
    env = map_env
    env.m.tick()
    env.finish(raw="{")
    env.t += 4000
    env.m.tick()
    assert len(env.launched) == 2


def test_a_run_that_was_refused_whole_can_find_all_pairs_again(map_env):
    env = map_env
    env.m.tick()
    env.finish([])
    s = env.m._load()
    assert len(s["unlabelled"]) == 2 and s["labels"] == {}


# ---- the validations of the concept and the plan
def world(tmp_path, **kw):
    fake = Fake()
    return Features(tmp_path, fake.launch, fake.is_active, auto_review=True, committer=FakeCommit(), polish=lambda: ("MEDIUM", 3),
                    polish_checks=lambda: ("HIGH", 1), **kw), fake


@pytest.mark.with_concept
@pytest.mark.parametrize("phase", ["plan", "concept"])
@pytest.mark.parametrize("verdict", ["APPROVED", "WITH RESERVATIONS", "BLOCKED"])
def test_medium_findings_of_a_validation_wait_for_the_user(tmp_path, phase, verdict):
    fs, fake = world(tmp_path)
    fid = at_check(fs, fake, tmp_path, phase)
    n = len(fake.calls)
    g = finish_stage(fs, fake, tmp_path, fid, SUBS[phase][2], check(verdict, "MEDIUM"))
    assert g["status"] == "awaiting" and len(fake.calls) == n


@pytest.mark.with_concept
@pytest.mark.parametrize("phase", ["plan", "concept"])
def test_high_findings_go_back_once(tmp_path, phase):
    fs, fake = world(tmp_path)
    fid = at_check(fs, fake, tmp_path, phase)
    _, art, review, _, limit = SUBS[phase]
    assert finish_stage(fs, fake, tmp_path, fid, review, check("BLOCKED", "HIGH", "MEDIUM"))["status"] == "working"
    assert "CRITICAL, HIGH." in " ".join(fake.calls[-1]["task"].split())
    finish_stage(fs, fake, tmp_path, fid, art, "# again")
    g = finish_stage(fs, fake, tmp_path, fid, review, check("BLOCKED", "HIGH"))
    assert g["status"] == "awaiting" and g["history"][-1]["event"] == limit


def test_the_review_of_the_code_still_sends_medium_back(tmp_path):
    fs, fake = world(tmp_path)
    f = feature_in_build(fs, fake, tmp_path)
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    assert finish_stage(fs, fake, tmp_path, f["id"], "review.md", check("WITH RESERVATIONS", "MEDIUM") + TESTS_OK)["stage"] == "build"


def test_autopilot_stops_at_a_plan_with_medium_findings(tmp_path):
    fs, fake = world(tmp_path)
    f = fs.create("Alfa", "Login", "x", None, kind="maintenance", autopilot=True)
    (tmp_path / "features" / f["id"] / "questions.json").write_text("[]", encoding="utf-8")
    finish_stage(fs, fake, tmp_path, f["id"], "plan.md", "# plan")
    g = finish_stage(fs, fake, tmp_path, f["id"], "plan-review.md", check("WITH RESERVATIONS", "MEDIUM"))
    assert (g["stage"], g["status"]) == ("plan", "awaiting") and g["history"][-1]["event"] == "autopilot stopped"


def test_the_build_is_told_about_the_findings_the_user_left_open_in_the_plan(tmp_path):
    fs, fake = world(tmp_path)
    fid = at_check(fs, fake, tmp_path, "plan")
    finish_stage(fs, fake, tmp_path, fid, "plan-review.md", check("WITH RESERVATIONS", "MEDIUM", "LOW"))
    fs.approve(fid)
    task = fake.calls[-1]["task"]
    assert "**[MEDIUM] a — b:** c" in task and "**[LOW] a — b:** c" not in task
    (tmp_path / "features" / fid / "work").mkdir()                # it had started when it was cut, and starts again
    fake.active.clear()
    fs.list()
    fs.retry(fid)
    assert "**[MEDIUM] a — b:** c" in fake.calls[-1]["task"]


@pytest.mark.parametrize("cfg,want", [(None, ("HIGH", 1)), ({"severity": "MEDIUM", "max_rounds": 2}, ("MEDIUM", 2)), ({"severity": "off"}, None),
                                      ({"severity": "?"}, ("HIGH", 1)), ({"max_rounds": 0}, None)])
def test_the_setting_of_the_validations(monkeypatch, cfg, want):
    monkeypatch.setitem(chief.CFG, "validation_until_clean", cfg)
    assert chief.validation_polish() == want


# ---- the effort of the curation
def test_the_curation_takes_a_model_and_an_effort(monkeypatch, tmp_path):
    monkeypatch.setitem(chief.CFG, "phase_efforts", {"curation": "medium"})
    monkeypatch.setitem(chief.CFG, "phase_models", {"curation": "opus"})
    cmd, _ = chief.curator_command(tmp_path, "x")
    assert cmd[cmd.index("--effort") + 1] == "medium" and cmd[cmd.index("--model") + 1] == "opus" and cmd[-2:] == ["--", "x"]
    assert "curation" in ms.PHASES
    monkeypatch.setitem(chief.CFG, "phase_efforts", {})
    monkeypatch.setitem(chief.CFG, "phase_models", {"curation": "--bad"})
    cmd, _ = chief.curator_command(tmp_path, "x")
    assert "--effort" not in cmd and "--model" not in cmd


# ---- going on after a limit
class Resume:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def __call__(self, worker_id, project, prompt, model, extra_dirs, **kw):
        self.calls.append((worker_id, prompt, model, kw))
        if isinstance(self.ok, Exception):
            raise self.ok
        return {"id": worker_id, "name": "cos-w1"} if self.ok else None


def paused(tmp_path, resume):
    fake, limits = Fake(), Limits()
    fs = Features(tmp_path, fake.launch, fake.is_active, auto_review=True, limit=limits, resume=resume)
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    fs.list()
    return fs, fake, limits, f["id"]


def test_a_phase_cut_by_a_limit_goes_on_in_its_own_session(tmp_path):
    resume = Resume()
    fs, fake, limits, fid = paused(tmp_path, resume)
    assert fs.auto_resume(AFTER) == [fid]
    g = next(x for x in fs.list() if x["id"] == fid)
    assert len(fake.calls) == 1 and resume.calls[0][0] == "w1" and "limit" in resume.calls[0][1]
    assert g["worker_id"] == "w1" and g["status"] == "working" and "worker continued" in [h["event"] for h in g["history"]]


@pytest.mark.parametrize("ok", [False, RuntimeError("no")])
def test_it_starts_again_when_the_session_cannot_go_on(tmp_path, ok):
    fs, fake, limits, fid = paused(tmp_path, Resume(ok))
    assert fs.auto_resume(AFTER) == [fid]
    assert len(fake.calls) == 2 and next(x for x in fs.list() if x["id"] == fid)["worker_id"] == "w2"


def test_a_notice_still_at_the_end_of_the_log_does_not_pause_what_has_just_continued(tmp_path):
    fs, fake, limits, fid = paused(tmp_path, Resume())
    fs._grace = 60
    fs.auto_resume(AFTER)
    assert "paused" not in next(x for x in fs.list() if x["id"] == fid)           # Claude Code has not logged the new message yet
    fs._grace = 0
    assert "paused" in next(x for x in fs.list() if x["id"] == fid)               # it really is at a limit again


def reply(text="working on it"):
    return json.dumps({"type": "assistant", "message": {"id": "m1", "model": "claude-opus-5-6", "content": [{"type": "text", "text": text}],
                                                        "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n"


@pytest.fixture
def cut(two_accounts, monkeypatch):
    """A worker of «Conta 1» with some work in its log, ended by a limit."""
    fake, *_ = two_accounts if isinstance(two_accounts, tuple) else (two_accounts,)
    w = chief.launch_worker("Alfa", "do it", "opus", effort="high")
    sid = w["id"] + "-1111-2222-3333-444444444444"
    log = Path(chief.usage.claude_dir()) / "projects" / "logs" / f"{sid}.jsonl"
    log.write_text(reply(), encoding="utf-8")
    monkeypatch.setattr(chief, "END_WAIT_S", 0)
    launched = []
    real = chief._claude

    def spy(cmd, account, **kw):
        if "--resume" in cmd:
            launched.append((cmd, (account or {}).get("name")))
            return type("R", (), {"stdout": f"backgrounded · {w['id']}", "stderr": "", "returncode": 0})()
        return real(cmd, account, **kw)
    monkeypatch.setattr(chief, "_claude", spy)
    return fake, w, sid, log, launched


def go_on(w, model="opus", effort="high"):
    return chief.resume_worker(w["id"], "Alfa", "go on", model, [], effort=effort)


def test_on_the_same_account_the_session_is_woken_with_its_saved_options(cut, monkeypatch):
    fake, w, sid, _, launched = cut
    fake.agents[""] = fake.agents[str(chief.usage.claude_dir())] = [{"id": w["id"], "kind": "background", "state": "done"}]
    monkeypatch.setattr(chief, "pick_account", lambda: chief.account_of(w["id"]))
    n = len(chief.load_workers())
    assert go_on(w)["id"] == w["id"]
    assert launched[0][0] == ["claude", "--bg", "--resume", sid, "--", "go on"]        # any option would start a copy of the session
    assert len(chief.load_workers()) == n and chief.load_workers()[-1]["resumed"] == 1


def test_on_another_account_every_option_is_given_again_and_the_account_is_recorded(cut, monkeypatch):
    fake, w, sid, _, launched = cut
    monkeypatch.setattr(chief, "pick_account", lambda: chief.ACCOUNTS.named("Conta 2"))
    assert go_on(w)["id"] == w["id"]
    cmd, account = launched[0]
    assert account == "Conta 2" and cmd[cmd.index("--resume") + 1] == sid and cmd[cmd.index("-n") + 1] == w["name"]
    assert cmd[cmd.index("--permission-mode") + 1] == "auto" and cmd[cmd.index("--model") + 1] == "opus" and cmd[-2:] == ["--", "go on"]
    assert any(x.startswith("--disallowedTools=") for x in cmd) and "--plugin-dir" in cmd
    assert chief.load_workers()[-1]["account"] == "Conta 2"


def test_only_the_account_a_session_went_on_in_says_how_it_is(cut, monkeypatch):
    fake, w, *_ = cut
    for home, state in (("Conta 2", "working"), ("Conta 1", "stopped")):
        chief._save_workers([{**w, "account": home}])
        lists = {"Conta 1": "stopped", "Conta 2": "working"}
        monkeypatch.setattr(chief, "_agents_or_last", lambda a: [{"id": w["id"], "kind": "background", "state": lists[a["name"]]}])   # noqa: B023
        assert [s["state"] for s in chief.sessions_checked()] == [state]


def test_the_account_it_left_is_still_known_to_be_at_its_limit(cut, monkeypatch):
    _, w, _, log, _ = cut
    now = datetime.now()
    log.write_text(reply() + api_error(now - timedelta(minutes=1), LIMIT.format(now + timedelta(days=2))) + "\n", encoding="utf-8")
    chief.ACCOUNTS.forget()
    assert chief.pick_account()["name"] == "Conta 2"
    assert go_on(w)["account"] == "Conta 2"
    log.write_text(reply(), encoding="utf-8")                    # the session goes on: its log no longer ends at the notice
    chief.ACCOUNTS.forget()
    assert chief.ACCOUNTS.status(fresh=True)[0]["blocked_until"] and chief.pick_account()["name"] == "Conta 2"


def test_it_is_not_resumed_with_another_model_or_effort_nor_without_work_done(cut):
    fake, w, _, log, launched = cut
    assert go_on(w, model="sonnet") is None and go_on(w, effort="low") is None
    log.write_text("", encoding="utf-8")
    assert go_on(w) is None and chief.resume_worker("ffffffff", "Alfa", "x") is None and launched == []


def test_it_is_not_resumed_while_the_old_session_may_be_alive(cut, monkeypatch):
    _, w, _, _, launched = cut
    monkeypatch.setattr(chief, "end_worker", lambda i: False)
    assert go_on(w) is None and launched == []


def test_the_prompt_to_go_on_exists_in_both_languages():
    assert "limit" in features.prompts.RESUMED and "limite" in features.prompts_pt.RESUMED
