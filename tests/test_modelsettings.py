"""«Models» in Settings: what may be saved, what each line says will happen, and what a save does to the phases that are waiting."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import modelsettings as ms  # noqa: E402
from features import WORKING, FeatureError, Features  # noqa: E402
from test_auto_review import REVIEW_OK, Fake, FakeCommit, finish_stage  # noqa: E402
from test_concept_flow import CONCEPT  # noqa: E402

QWEN, LAPTOP = "http://pc:8080/", "http://laptop:8080/"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """projects.json with two profiles (qwen → qwen-laptop → ""), the same thing in effect, and nobody allowed to probe."""
    s = str(tmp_path / "qwen.settings.json")
    cfg = {"vault": "", "roots": [], "models": ["opus", "sonnet", "haiku"], "keep": {"me": 1},
           "model_profiles": {"qwen": {"settings": s, "health": QWEN, "fallback": "qwen-laptop"},
                              "qwen-laptop": {"settings": s, "health": LAPTOP, "fallback": ""}, "always": {"settings": s}}}
    chief.HOME.mkdir(parents=True)
    file = chief.HOME / "projects.json"

    def put(also_in_effect=True, **kw):
        cfg.update(kw)
        file.write_text(json.dumps(cfg), encoding="utf-8")
        if also_in_effect:
            monkeypatch.setattr(chief, "CFG", dict(cfg))
    put()
    chief._HEALTH.clear()
    monkeypatch.setattr(chief, "_probe", lambda *a, **k: pytest.fail("a server was probed"))
    yield put, file
    chief._HEALTH.clear()


def saved(file):
    return json.loads(file.read_text(encoding="utf-8"))


def health(**up):
    for name, value in up.items():
        chief._HEALTH[{"qwen": QWEN, "laptop": LAPTOP}[name]] = (time.time(), value)


def row(phase):
    return next(r for r in ms.view()["rows"] if r["phase"] == phase)


# ---------------------------------------------------------------- saving
@pytest.mark.parametrize("bad,match", [
    ({"phase_models": {"bild": "opus"}}, "unknown phase: bild"),
    ({"phase_models": {"feature:qa": "opus"}}, "unknown phase: feature:qa"),
    ({"phase_models": {"analysis:plan": "opus"}}, "unknown phase"),
    ({"phase_models": {"build": "gpt"}}, "unknown model"),
    ({"phase_models": {"build": 7}}, "unknown model"),
    ({"phase_models": {"build": "bad name; rm"}}, "unknown model"),
    ({"phase_models": {"build": ""}}, "cannot follow"),
    ({"phase_models": {"sanitize": ""}}, "cannot follow"),
    ({"phase_models": ["build"]}, "must be objects"),
    ({"phase_efforts": {"build": "turbo"}}, "unknown effort: turbo"),
    ({"phase_efforts": {"build": ["low"]}}, "unknown effort"),
    ({"phase_efforts": {"feature:build": "low"}}, "unknown phase"),
    ({"phase_efforts": None}, "must be objects"),
    ({"anthropic_fallback": "false"}, "true or false"),
    ({"anthropic_fallback": None}, "true or false"),
    ({"vault": "/x"}, "unknown field: vault"),
])
def test_one_bad_value_refuses_everything(env, bad, match):
    _, file = env
    before, cfg = file.read_bytes(), dict(chief.CFG)
    good = {"phase_models": {"plan": "opus"}, "phase_efforts": {"plan": "high"}, "anthropic_fallback": False}
    body = {k: ({**good[k], **bad[k]} if isinstance(bad.get(k), dict) else bad.get(k, good.get(k))) for k in {**good, **bad}}
    with pytest.raises(ValueError, match=match):
        ms.save(body)
    assert file.read_bytes() == before and chief.CFG == cfg


@pytest.mark.parametrize("body", [{}, {"phase_models": {}}, {"expect": "x"}])
def test_nothing_to_save_is_said(env, body):
    with pytest.raises(ValueError, match="nothing to save"):
        ms.save(body)


def test_a_menu_model_the_command_line_would_not_take_is_refused(env):
    put, _ = env
    put(models=["opus", "my model"])                        # in the menu, but `route` would ignore it
    with pytest.raises(ValueError, match="unknown model"):
        ms.save({"phase_models": {"build": "my model"}})


def test_saving_changes_the_route_at_once(env):
    put, file = env
    put(phase_models={"plan": "opus"}, phase_efforts={"plan": "high"})
    assert ms.save({"phase_models": {"build": "qwen"}, "phase_efforts": {"build": "low"}}) == {"saved": True}
    assert chief.route("build", "opus") == ("qwen", "low") and chief.route("plan") == ("opus", "high")
    assert ms.save({"phase_models": {"build": None}, "phase_efforts": {"build": None}, "anthropic_fallback": False}) == {"saved": True}
    assert chief.route("build", "opus") == ("opus", None) and chief.anthropic_fallback() is False
    got = saved(file)
    assert got["phase_models"] == {"plan": "opus"} and got["phase_efforts"] == {"plan": "high"} and got["anthropic_fallback"] is False
    assert got["keep"] == {"me": 1} and got["model_profiles"] == chief.CFG["model_profiles"]


def test_follow_the_request(env):
    _, file = env
    ms.save({"phase_models": {"qa": "", "feature:build": "", "build": "opus"}})
    assert chief.route("qa") == (None, None) and chief.route("qa", "haiku") == ("haiku", None)
    assert chief.route("build", "haiku", "feature") == ("haiku", None) and chief.route("build", "haiku", "fix") == ("opus", None)
    ms.save({"phase_models": {"qa": None}})
    assert chief.route("qa") == ("sonnet", None) and "qa" not in saved(file)["phase_models"]


def test_sanitize_takes_no_profile(env):
    with pytest.raises(ValueError, match="model profile"):
        ms.save({"phase_models": {"sanitize": "qwen"}})
    assert ms.save({"phase_models": {"sanitize": "haiku"}, "phase_efforts": {"sanitize": "low"}}) == {"saved": True}


def test_a_map_that_is_not_an_object_in_the_file_is_not_replaced(env):
    put, file = env
    put(phase_efforts=["low"])
    before = file.read_bytes()
    with pytest.raises(ValueError, match="fix them first"):
        ms.save({"phase_models": {"build": "opus"}})
    assert file.read_bytes() == before


def test_a_save_puts_the_hand_edits_of_these_keys_in_effect_and_nothing_else(env):
    put, _ = env
    put(also_in_effect=False, phase_models={"build": "opus"}, anthropic_fallback=False, keep={"me": 2})
    ms.save({"phase_models": {"qa": "haiku"}})
    assert chief.CFG["phase_models"] == {"build": "opus", "qa": "haiku"} and chief.CFG["anthropic_fallback"] is False
    assert chief.CFG["keep"] == {"me": 1} and "phase_efforts" not in chief.CFG


# ---------------------------------------------------------------- what the section shows
def test_the_pairs_are_the_phases_each_kind_really_has(env):
    got = ms.pairs()
    assert ("feature", "build") in got and ("fix", "spec") in got and ("release", "plan") in got and ("ship", "review") in got
    assert ("fix", "concept") not in got and ("analysis", "plan") not in got and len(got) == len(set(got))
    assert not [p for p in got if p[1] in ("qa", *ms.VAULT_JOBS)]


@pytest.mark.with_concept
def test_the_pairs_include_the_concept(env):
    assert ("feature", "concept") in ms.pairs() and ("maintenance", "concept-validation") in ms.pairs()


def test_the_rows_come_in_order_and_the_vault_check_only_with_a_vault(env, monkeypatch, tmp_path):
    assert [r["phase"] for r in ms.view()["rows"]] == [p for p in ms.PHASES if p not in ms.VAULT_JOBS]
    monkeypatch.setattr(chief, "VAULT", tmp_path)
    assert [r["phase"] for r in ms.view()["rows"]] == list(ms.PHASES)
    v = ms.view()
    assert v["models"] == ["opus", "sonnet", "haiku"] and v["profiles"] == ["qwen", "qwen-laptop", "always"]
    assert v["efforts"] == list(chief.EFFORTS) and v["anthropic_fallback"] is True


def test_handwritten_values_are_shown_and_kept(env, monkeypatch, tmp_path):
    put, file = env
    monkeypatch.setattr(chief, "VAULT", tmp_path)
    models = {"build": "claude-opus-5-5", "plan": "bad name; rm", "spec": 7, "review": "", "qa": "", "sanitize": "qwen", "concept": "sonnet",
              "feature:build": "", "fix:build": "gone", "feature:qa": "opus", "bild": "x" * 200}
    put(phase_models=models, phase_efforts={"build": "turbo", "plan": "high", "feature:build": "low"})
    v = ms.view()
    assert {r["phase"]: (r["model"], r["model_state"]) for r in v["rows"]} == {
        "concept": ("sonnet", "menu"), "concept-validation": ("", "default"), "spec": ("7", "invalid"), "plan": ("bad name; rm", "invalid"),
        "plan-validation": ("", "default"), "build": ("claude-opus-5-5", "offmenu"), "review": ("", "default"), "qa": ("", "follow"),
        "sanitize": ("qwen", "noprofile"), "curation": ("", "default")}
    assert [(r["effort"], r["effort_state"]) for r in v["rows"] if r["phase"] in ("build", "plan", "qa")] == [("high", "ok"), ("turbo", "invalid"), ("", "default")]
    assert [(e["key"], e["kind"], e["phase"], e["model"], e["model_state"]) for e in v["exceptions"]] == [
        ("feature:build", "feature", "build", "", "follow"), ("fix:build", "fix", "build", "gone", "offmenu")]
    assert v["dead"] == [{"map": "phase_models", "key": "feature:qa", "value": "opus"}, {"map": "phase_models", "key": "bild", "value": "x" * 80},
                         {"map": "phase_efforts", "key": "feature:build", "value": "low"}]
    assert not any(r["warn"] for r in v["rows"])
    ms.save({"phase_models": {"concept": "opus"}})
    assert saved(file)["phase_models"] == {**models, "concept": "opus"}                 # the others exactly as they were written
    ms.save({"phase_models": {"feature:qa": None, "bild": None}, "phase_efforts": {"feature:build": None}})
    assert ms.view()["dead"] == []


def test_malformed_sections_do_not_break_the_screen(env):
    put, _ = env
    put(phase_models=["x"], phase_efforts="high")
    assert {r["model_state"] for r in ms.view()["rows"]} == {"default"}


def test_a_profile_that_is_gone_is_off_the_menu_and_has_no_warning(env):
    put, _ = env
    put(phase_models={"build": "old-qwen"})
    assert (row("build")["model_state"], row("build")["warn"]) == ("offmenu", None)


# ---------------------------------------------------------------- the warnings
def test_the_view_never_probes(env):
    put, _ = env                                             # `_probe` fails the test when called
    put(phase_models={"build": "qwen", "feature:review": "qwen", "plan": "always"})
    assert row("build")["warn"] == {"state": "unknown", "down": [], "unknown": "qwen", "to": "", "effect": ""}
    assert ms.view()["exceptions"][0]["warn"]["state"] == "unknown"
    assert row("plan")["warn"] is None                       # without a `health` URL it counts as on


def test_the_warning_follows_the_whole_chain(env):
    put, _ = env
    put(phase_models={"build": "qwen"})
    health(qwen=True)
    assert row("build")["warn"] is None
    health(qwen=False)
    assert row("build")["warn"] == {"state": "unknown", "down": ["qwen"], "unknown": "qwen-laptop", "to": "", "effect": ""}
    health(laptop=True)
    assert row("build")["warn"] == {"state": "moved", "down": ["qwen"], "unknown": "", "to": "qwen-laptop", "effect": ""}
    health(laptop=False)
    assert row("build")["warn"] == {"state": "down", "down": ["qwen", "qwen-laptop"], "unknown": "", "to": "", "effect": "runs"}


@pytest.mark.parametrize("fallback", ["nobody", "qwen"])
def test_a_chain_to_nowhere_or_in_a_circle_ends(env, fallback):
    put, _ = env
    put(phase_models={"build": "qwen"}, model_profiles={"qwen": {"settings": str(Path("/x").absolute()), "health": QWEN, "fallback": fallback}})
    health(qwen=False)
    assert row("build")["warn"]["state"] == "down" and row("build")["warn"]["down"] == ["qwen"]


# ---- the same words, checked against what the pipeline does
def world(tmp_path):
    """The real `Features` with the real routing and resolver; only the launcher is fake."""
    fake, models = Fake(), []

    def launch(project, task, model, extra_dirs, label=None, **kw):
        models.append(model)
        return fake.launch(project, task, model, extra_dirs, label=label)
    fs = Features(tmp_path / "state", launch, fake.is_active, auto_review=True, committer=FakeCommit(), route=chief.route,
                  route_step=chief.route_step, resolve=chief.resolve_profile, slots=chief.profile_slots)
    return fs, fake, models


BEFORE = {"concept": 0, "concept-validation": 1, "spec": 2, "plan": 3, "plan-validation": 4, "build": 5, "review": 6}


def drive(fs, fake, root, phase):
    """A feature, up to the moment `phase` is launched (its own launch included)."""
    f = fs.create("Alfa", "Login", "x", "opus")
    fid = f["id"]
    steps = [lambda: finish_stage(fs, fake, root, fid, "concept.md", CONCEPT),
             lambda: (finish_stage(fs, fake, root, fid, "concept-review.md", REVIEW_OK), fs.approve(fid)),
             lambda: (finish_stage(fs, fake, root, fid, "spec.md"), fs.approve(fid)),
             lambda: finish_stage(fs, fake, root, fid, "plan.md"),
             lambda: (finish_stage(fs, fake, root, fid, "plan-review.md", REVIEW_OK), fs.approve(fid)),
             lambda: ((root / "features" / fid / "work").mkdir(parents=True), finish_stage(fs, fake, root, fid, "report.md"))]
    for step in steps[:BEFORE[phase]]:
        step()
    return next(x for x in fs.list() if x["id"] == fid)


@pytest.mark.with_concept
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("phase", [*BEFORE, "qa"])
def test_the_warning_says_what_the_pipeline_does(env, tmp_path, phase, fallback):
    put, _ = env
    put(phase_models={phase: "qwen"}, anthropic_fallback=fallback)
    health(qwen=False, laptop=False)
    fs, fake, models = world(tmp_path)
    root, warn = tmp_path / "state", row(phase)["warn"]
    assert warn["state"] == "down" and warn["down"] == ["qwen", "qwen-laptop"]
    f = drive(fs, fake, root, phase if phase != "qa" else "concept")
    if fallback:
        if phase == "qa":
            fs.ask(f["id"], "why?")
        assert warn["effect"] == "runs" and warn["to"] == "" and models[-1] == "opus" and not f.get("queued")      # the request's own
        return
    if phase == "qa":
        assert warn["effect"] == "refuse"
        with pytest.raises(FeatureError, match="unavailable"):
            fs.ask(f["id"], "why?")
    elif phase.endswith("-validation"):
        state, name = {"concept-validation": ("cv", "concept validation failed"), "plan-validation": ("pv", "plan validation failed")}[phase]
        assert warn["effect"] == "skip" and not f.get("queued") and f["status"] == "awaiting" and f[state]["checking"] is False
        assert any(h["event"] == name for h in f["history"])
    else:
        assert warn["effect"] == "wait" and f["queued"]["stage"] == phase and f["status"] == WORKING


def test_a_chain_that_ends_on_a_menu_model_names_it(env):
    put, _ = env
    put(phase_models={"build": "qwen"}, model_profiles={"qwen": {"settings": str(Path("/x").absolute()), "health": QWEN, "fallback": "sonnet"}})
    health(qwen=False)
    assert (row("build")["warn"]["effect"], row("build")["warn"]["to"]) == ("runs", "sonnet")


# ---------------------------------------------------------------- phases that are waiting
@pytest.fixture
def waiting(env, tmp_path):
    """An `opus` request whose implementation is routed to qwen, off, without falling back to Anthropic: it waits."""
    put, file = env
    put(phase_models={"build": "qwen"}, anthropic_fallback=False)
    health(qwen=False, laptop=False)
    fs, fake, models = world(tmp_path)

    def add(title="Login", **kw):
        f = fs.create("Alfa", title, "x", "opus", kind="maintenance", **kw)
        finish_stage(fs, fake, tmp_path / "state", f["id"], "plan.md")
        finish_stage(fs, fake, tmp_path / "state", f["id"], "plan-review.md", REVIEW_OK)
        fs.approve(f["id"])
        f = next(x for x in fs.list() if x["id"] == f["id"])
        assert f.get("queued")
        return f

    def save(body):
        with fs.holding():
            return ms.save(body, effect=lambda b, a: fs.queue_effect(b, a, chief.profile_cached))
    return fs, models, add, save, file


def to(model, n=1, anthropic=False, wait=False, unknown=False):
    return {"model": model, "n": n, "anthropic": anthropic, "wait": wait, "unknown": unknown}


def test_a_waiting_phase_asks_for_confirmation(waiting):
    fs, models, add, save, file = waiting
    f = add()
    before = file.read_bytes()
    r = save({"anthropic_fallback": True})
    assert r["saved"] is False and r["confirm"]["n"] == 1 and r["confirm"]["to"] == [to("opus", anthropic=True)]
    assert len(r["confirm"]["expect"]) == 16 and file.read_bytes() == before and chief.anthropic_fallback() is False
    assert save({"anthropic_fallback": True, "expect": "0" * 16})["saved"] is False
    assert save({"anthropic_fallback": True, "expect": r["confirm"]["expect"]}) == {"saved": True}
    assert fs.start_queued() == [f["id"]] and models[-1] == "opus"


def test_the_confirmation_is_for_the_change_it_showed(waiting):
    _, _, add, save, _ = waiting
    add()
    expect = save({"anthropic_fallback": True})["confirm"]["expect"]
    assert save({"phase_models": {"build": "sonnet"}, "expect": expect})["confirm"]["to"] == [to("sonnet", anthropic=True)]


def test_a_changed_count_asks_again(waiting):
    _, _, add, save, file = waiting
    add()
    expect = save({"anthropic_fallback": True})["confirm"]["expect"]
    add("Second")
    before = file.read_bytes()
    r = save({"anthropic_fallback": True, "expect": expect})
    assert r["saved"] is False and r["confirm"]["n"] == 2 and r["confirm"]["to"] == [to("opus", 2, anthropic=True)]
    assert file.read_bytes() == before


def test_an_unchecked_server_is_not_claude_code(waiting):
    _, _, add, save, file = waiting
    add()
    chief._HEALTH.clear()
    before = file.read_bytes()
    r = save({"anthropic_fallback": True})
    assert r["confirm"]["n"] == 1 and r["confirm"]["to"] == [to("qwen", unknown=True)] and file.read_bytes() == before
    direct = save({"phase_models": {"build": "opus"}})
    assert direct["confirm"]["to"] == [to("opus", anthropic=True)]                       # the new destination is certain
    health(qwen=False, laptop=False)                                                     # the ticker looked meanwhile
    again = save({"anthropic_fallback": True, "expect": r["confirm"]["expect"]})
    assert again["saved"] is False and again["confirm"]["to"] == [to("opus", anthropic=True)]
    chief._HEALTH.clear()
    assert save({"anthropic_fallback": True, "expect": r["confirm"]["expect"]}) == {"saved": True}


def test_what_is_not_known_of_one_request_says_nothing_of_another(waiting):
    fs, _, add, save, _ = waiting
    add()
    other = add("Second")
    chief._HEALTH.clear()
    all_ = fs._load()
    next(f for f in all_ if f["id"] == other["id"])["phase_models"] = {"build": "always"}
    fs._save(all_)
    r = save({"phase_models": {"build": "haiku"}, "anthropic_fallback": True})
    assert r["confirm"]["to"] == [to("haiku", anthropic=True)]              # the one that chose «always» on its card does not move


def test_changes_that_move_no_waiting_phase_are_saved_at_once(waiting):
    _, _, add, save, _ = waiting
    add()
    assert save({"phase_efforts": {"build": "low"}}) == {"saved": True}
    assert save({"phase_models": {"review": "haiku"}}) == {"saved": True}
    chief._HEALTH.clear()
    assert save({"phase_efforts": {"build": "high"}}) == {"saved": True}


def test_moving_to_another_profile_or_to_a_wait_is_not_anthropic(waiting):
    put_, _, add, save, _ = waiting
    add()
    assert save({"phase_models": {"build": "always"}})["confirm"]["to"] == [to("always")]


def test_a_choice_on_the_card_is_not_moved_by_a_line(waiting):
    _, _, add, save, _ = waiting
    add(phase_models={"build": "qwen"})
    assert save({"phase_models": {"build": "opus"}}) == {"saved": True}


def test_hand_edits_waiting_in_the_file_are_counted_too(waiting):
    _, _, add, save, file = waiting
    add()
    cfg = saved(file)
    file.write_text(json.dumps({**cfg, "phase_models": {"build": "haiku"}}), encoding="utf-8")
    assert save({"phase_models": {"qa": "opus"}})["confirm"]["to"] == [to("haiku", anthropic=True)]


def test_the_forecast_changes_nothing(waiting):
    fs, _, add, _, _ = waiting
    add()
    before = fs._file.read_bytes()
    fs.queue_effect(chief.CFG, {**chief.CFG, "anthropic_fallback": True}, chief.profile_cached)
    assert fs._file.read_bytes() == before
