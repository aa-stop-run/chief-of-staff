"""Choosing the model of each phase per request: the defaults come from the pipeline, then the configuration, and the user may
change any of them in «+ New request». Order: the request's choice, the pipeline's step, `phase_models` ("<kind>:<phase>", then
the phase), the request's model, the built-in default."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import pipelines  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from test_auto_review import REVIEW_OK, Fake, finish_stage  # noqa: E402


@pytest.fixture
def cfg(monkeypatch):
    def set_(models=None, efforts=None):
        monkeypatch.setitem(chief.CFG, "phase_models", models or {})
        monkeypatch.setitem(chief.CFG, "phase_efforts", efforts or {})
        monkeypatch.setitem(chief.CFG, "model_profiles", {})
    set_()
    return set_


# ---------------------------------------------------------------- the order
def test_the_pipeline_step_now_wins_over_the_configuration(cfg):
    cfg(models={"build": "sonnet", "feature:plan": "haiku"})
    assert chief.route_step({"id": "build", "phase": "build", "model": "opus"}, "", kind="feature") == ("opus", None)
    assert chief.route_step({"id": "plan", "phase": "plan", "model": "opus"}, "", kind="feature") == ("opus", None)
    assert chief.route_step({"id": "build", "phase": "build"}, "", kind="feature") == ("sonnet", None)


def test_a_pipeline_step_keeps_the_configured_effort_when_it_has_none(cfg):
    cfg(efforts={"build": "high"})
    assert chief.route_step({"id": "build", "phase": "build", "model": "opus"}, "") == ("opus", "high")
    assert chief.route_step({"id": "plan", "phase": "plan", "effort": "low"}, "") == (None, "low")


# ---------------------------------------------------------------- the defaults shown in the dialog
def _builtin(kind):
    return pipelines.load(pipelines.builtin_dir() / f"{kind}.json", builtin=True)


def test_defaults_list_each_worker_phase_once_with_where_its_model_comes_from(cfg):
    cfg(models={"feature:build": "qwen", "review": "opus"})
    steps = _builtin("feature").steps
    rows = chief.phase_defaults(steps, "feature")
    by = {r["phase"]: r for r in rows}
    want = [s["phase"] for s in steps if s.get("type") in ("worker", "check")]
    assert [r["phase"] for r in rows] == list(dict.fromkeys(want)) and {"spec", "plan", "build", "review"} <= set(by)
    assert by["build"]["model"] == "qwen" and by["build"]["source"] == "config"
    assert by["review"]["model"] == "opus" and by["review"]["source"] == "config"
    assert by["spec"]["model"] == "" and by["spec"]["source"] == "claude"            # Claude Code's own default
    assert all(r["label"] for r in rows)


def test_defaults_say_when_the_pipeline_sets_the_model(cfg):
    steps = [dict(s, model="haiku") if s.get("phase") == "plan" else s for s in _builtin("fix").steps]
    by = {r["phase"]: r for r in chief.phase_defaults(steps, "fix")}
    assert by["plan"] == {**by["plan"], "model": "haiku", "source": "pipeline"}


# ---------------------------------------------------------------- the request's own choice
def _world(tmp_path, route_step=chief.route_step):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)

    return Features(tmp_path, launch, fake.is_active, auto_review=True, route_step=route_step), fake, calls


def test_the_request_choice_wins_for_its_phases_only(cfg, tmp_path):
    cfg(models={"build": "sonnet", "plan": "opus"})
    fs, fake, calls = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"build": "qwen", "plan-validation": "haiku"})
    assert f["phase_models"] == {"build": "qwen", "plan-validation": "haiku"}
    assert calls[-1] == ("one-plan", "opus")                                         # not chosen: the configuration
    finish_stage(fs, fake, tmp_path, f["id"], "plan.md")
    assert calls[-1][1] == "haiku"                                                   # the plan validation, chosen
    finish_stage(fs, fake, tmp_path, f["id"], "plan-review.md", REVIEW_OK)
    fs.approve(f["id"])
    assert calls[-1] == ("one-build", "qwen")


def test_an_empty_choice_means_the_default_and_is_not_stored(cfg, tmp_path):
    fs, _, _ = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"build": "", "plan": None})
    assert "phase_models" not in f


@pytest.mark.parametrize("bad", [{"spec": "opus"},                     # maintenance has no spec phase
                                 {"build": "bad name; rm -rf /"},
                                 {"build": 7}, ["build"], {"qa": "opus"}])
def test_a_choice_for_a_phase_the_request_does_not_have_or_a_bad_name_is_refused(cfg, tmp_path, bad):
    fs, _, calls = _world(tmp_path)
    with pytest.raises(FeatureError):
        fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models=bad)
    assert calls == [] and fs.list() == []


def test_the_parts_of_a_split_keep_the_choice(cfg, tmp_path):
    fs, fake, calls = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"build": "qwen"})
    parent = next(x for x in fs.list() if x["id"] == f["id"])
    child = {"id": "child-1", "title": "Part", "desc": "x", "project": "Alfa", "model": "", "lang": "en", "kind": "maintenance"}
    fs._inherit_choices(parent, child)
    assert child["phase_models"] == {"build": "qwen"}


# ---------------------------------------------------------------- over HTTP (the demo server: nothing real is touched)
@pytest.fixture
def srv(tmp_path):
    from test_demo_server import DemoServer
    s = DemoServer(tmp_path)
    yield s
    s.stop()


def test_the_dialog_gets_each_phase_default_and_the_models(srv):
    status, out = srv.get("/api/phase-models?kind=maintenance")
    assert status == 200 and [r["phase"] for r in out["phases"]][-2:] == ["build", "review"]
    assert out["models"] and all({"phase", "label", "model", "source"} <= set(r) for r in out["phases"])
    assert srv.get("/api/phase-models?kind=nope")[0] == 404
    assert srv.get("/api/phase-models?pipeline=ghost")[0] == 404


def test_a_request_is_created_with_its_choice_and_an_unknown_model_is_refused(srv):
    status, f = srv.post("/api/features", {"project": "Dotfiles", "title": "Tidy", "desc": "tidy", "kind": "maintenance",
                                           "phase_models": {"build": "sonnet", "review": ""}})
    assert status == 200 and f["phase_models"] == {"build": "sonnet"}
    status, out = srv.post("/api/features", {"project": "Dotfiles", "title": "Tidy2", "desc": "tidy", "kind": "maintenance",
                                             "phase_models": {"build": "gpt-9"}})
    assert status == 400 and "unknown model" in out["error"]


def test_changing_the_kind_drops_the_choices_for_phases_the_new_kind_lacks(cfg, tmp_path):
    fs, fake, calls = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="fix", phase_models={"spec": "opus", "build": "qwen"})
    fake.active.discard(f["worker_id"])
    (tmp_path / "features" / f["id"] / "spec.md").write_text("# spec", encoding="utf-8")
    fs.list()
    g = fs.set_kind(f["id"], "maintenance")
    assert g["phase_models"] == {"build": "qwen"}


def test_a_pipeline_id_that_is_not_an_id_is_a_404(srv):
    assert srv.get("/api/phase-models?pipeline=..%2F..%2Fx")[0] == 404


# ---------------------------------------------------------------- changing the choice of an open request
def test_an_open_request_changes_its_models_and_the_next_launch_uses_them(cfg, tmp_path):
    fs, fake, calls = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"review": "opus"})
    out = fs.set_phase_models(f["id"], {"build": "qwen", "review": ""})
    assert out["phase_models"] == {"build": "qwen"}                                  # the whole map is replaced
    assert any(h.get("event") == "models changed" for h in out.get("history", []))
    finish_stage(fs, fake, tmp_path, f["id"], "plan.md")
    finish_stage(fs, fake, tmp_path, f["id"], "plan-review.md", REVIEW_OK)
    fs.approve(f["id"])
    assert calls[-1] == ("one-build", "qwen")
    assert "phase_models" not in fs.set_phase_models(f["id"], {})                    # back to the defaults


@pytest.mark.parametrize("bad", [{"spec": "opus"}, {"build": "bad name; x"}, ["build"]])
def test_a_bad_change_is_refused_and_the_request_keeps_its_choice(cfg, tmp_path, bad):
    fs, _, _ = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"build": "qwen"})
    with pytest.raises(FeatureError):
        fs.set_phase_models(f["id"], bad)
    assert next(x for x in fs.list() if x["id"] == f["id"])["phase_models"] == {"build": "qwen"}


def test_a_closed_request_cannot_change_its_models(cfg, tmp_path):
    fs, _, _ = _world(tmp_path)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance")
    fs.cancel(f["id"])
    with pytest.raises(FeatureError, match="closed"):
        fs.set_phase_models(f["id"], {"build": "qwen"})


def test_the_card_reads_and_changes_an_open_request_models(srv):
    status, f = srv.post("/api/features", {"project": "Dotfiles", "title": "Tidy", "desc": "tidy", "kind": "maintenance"})
    assert status == 200
    status, view = srv.get(f"/api/phase-models?request={f['id']}")
    assert status == 200 and view["chosen"] == {} and "build" in [r["phase"] for r in view["phases"]] and view["models"]
    status, out = srv.post(f"/api/features/{f['id']}/models", {"phase_models": {"build": "sonnet"}})
    assert status == 200 and out["phase_models"] == {"build": "sonnet"}
    assert srv.get(f"/api/phase-models?request={f['id']}")[1]["chosen"] == {"build": "sonnet"}
    status, out = srv.post(f"/api/features/{f['id']}/models", {"phase_models": {"build": "gpt-9"}})
    assert status == 400 and "unknown model" in out["error"]
    assert srv.get("/api/phase-models?request=nope-1")[0] == 404
