"""The request type of the diagrams (`document`): hidden from what is offered, its three commands, where its worker starts and its prompt."""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import chief  # noqa: E402
import engine  # noqa: E402
import gates  # noqa: E402
import pipelines  # noqa: E402
import pipelines_store  # noqa: E402
import prompt_refs  # noqa: E402
import proposals  # noqa: E402
from features import Features  # noqa: E402
from test_accounts_launch import env  # noqa: E402,F401
from test_pipelines_schema import good  # noqa: E402

STEP = pipelines.load(ROOT / "scripts" / "pipelines_builtin" / "document.json", builtin=True).steps[0]


@pytest.fixture(autouse=True)
def short_paths(monkeypatch):
    """A permission rule has at most 200 characters, and the folders of the tests are long."""
    monkeypatch.setattr(chief, "ROOT", Path("/opt/chief"))
    monkeypatch.setattr(chief, "HOME", Path("/data"))


def request(**doc) -> dict:
    return {"id": "sequence-login-1", "title": "Sequence: login", "desc": "login", "project": "Alfa", "lang": "en", "kind": "document", "stage": "build", "rev": {},
            "model": "", "document": {"kind": "sequence", "subject": "login", "commit": "a" * 40, "branch": "main", **doc}}


def test_the_type_is_hidden_from_pipelines_and_proposals(tmp_path):
    assert "document" in pipelines.BUILTIN_IDS and "document" in pipelines.NO_AUTOPILOT and "document" not in pipelines.CONVERTIBLE
    assert "document" not in [r["id"] for r in pipelines_store.list_entries(tmp_path)] and "document" not in proposals.KINDS
    with pytest.raises(pipelines_store.StoreError):
        pipelines_store.get(tmp_path, "document")
    with pytest.raises(pipelines_store.StoreError):
        pipelines_store.create(tmp_path, {**good(), "id": "document"})
    with pytest.raises(Exception, match="asked for on the project's page"):
        Features(tmp_path, None, lambda w: True).create("P", "T", "D", None, kind="document")


def test_both_copies_of_the_definition_are_the_same():
    a, b = (ROOT / d / "document.json" for d in ("scripts/pipelines_builtin", "tests/legacy_pipelines"))
    assert a.read_bytes() == b.read_bytes()


@pytest.mark.parametrize("key,value", [("result", "candidate.json"), ("workdir", "request")])
def test_a_user_pipeline_cannot_use_result_or_workdir(key, value):
    d = copy.deepcopy(good())
    d["steps"][0][key] = value
    with pytest.raises(pipelines.PipelineError, match="unknown key"):
        pipelines.load(d)
    assert pipelines.load(d, builtin=True)
    for bad in ("../x.json", "a/b.json", "", 3, "source"):
        with pytest.raises(pipelines.PipelineError):
            pipelines.load({**d, "steps": [{**d["steps"][0], key: bad}, *d["steps"][1:]]}, builtin=True)


def test_the_worker_starts_in_the_request_folder_without_the_vault(env, monkeypatch):  # noqa: F811
    fake, _, tmp_path, p = env
    folder = tmp_path / "state" / "features" / "x-1"
    folder.mkdir(parents=True)
    monkeypatch.setattr(chief, "vault_enabled", lambda: True)
    where = []
    real = chief.subprocess.run
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **kw: (where.append((cmd, kw.get("cwd"))), real(cmd, **kw))[1])
    allow, deny = chief.tools_for_step(STEP, "document")
    w = chief.launch_worker("Alfa", "draw", cwd=str(folder), allow=allow, deny=deny)
    cmd, cwd = next((c, d) for c, d in where if c[1] == "--bg")
    assert cwd == str(folder) and "--add-dir" not in cmd and w["cwd"] == p["path"] and w["run_in"] == str(folder)
    assert str(folder) in cmd[-1] and "/inbox/" not in cmd[-1] and "proposals.py" not in cmd[-1] and "source/" in cmd[-1]
    assert chief.load_workers()[0]["run_in"] == str(folder)


def test_a_resumed_worker_goes_on_in_the_same_folder(env, monkeypatch):  # noqa: F811
    fake, second, tmp_path, p = env
    folder = tmp_path / "state" / "x-1"
    folder.mkdir(parents=True)
    w = chief.launch_worker("Alfa", "draw", cwd=str(folder))
    monkeypatch.setattr(chief.usage, "find_transcript", lambda *a, **k: tmp_path / f"{w['id']}-0000.jsonl")
    monkeypatch.setattr(chief, "_has_work", lambda log: True)
    monkeypatch.setattr(chief, "end_worker", lambda wid: True)
    where = []
    real = chief.subprocess.run
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **kw: (where.append((cmd, kw.get("cwd"))), real(cmd, **kw))[1])
    assert chief.resume_worker(w["id"], "Alfa", "go on")
    cmd, cwd = next((c, d) for c, d in where if c[1] == "--bg")
    assert cwd == str(folder) and "--add-dir" not in cmd


def test_its_rules_reach_the_worker_through_the_step(tmp_path):
    allow, deny = chief.tools_for_step(STEP, "document")
    prefix = chief.diagram_command()
    assert allow == [f"Bash({prefix} {c}:*)" for c in ("guide", "draft", "build")] and all(d in deny for d in engine.FIXED_DENY)
    calls = []
    fs = Features(tmp_path, lambda *a, **kw: calls.append((a, kw)) or {"id": "w1", "name": "n"}, lambda w: True, tools_for_step=chief.tools_for_step)
    f = request()
    fs._pipes[f["id"]] = (pipelines.load(ROOT / "scripts" / "pipelines_builtin" / "document.json", builtin=True), None)
    fs._spawn(f, "build", "task", ["/x"], "label")
    (_, _, _, dirs), kw = calls[0]
    assert kw["allow"] == allow and kw["cwd"] == str(fs._dir(f["id"])) and dirs == []
    fs._spawn(f, "qa", "task", ["/x"], "label")
    assert "cwd" not in calls[1][1] and calls[1][0][3] == ["/x"]


def test_the_rules_follow_the_data_folder(monkeypatch, tmp_path):
    before = chief.default_tools("document:build")
    monkeypatch.setattr(chief, "HOME", tmp_path / "other")
    assert before != chief.default_tools("document:build") and (tmp_path / "other").as_posix() in chief.default_tools("document:build")["allow"][0]
    assert chief.default_tools("document:review") is None and chief.default_tools("ship:build") is chief.DEFAULT_PHASE_TOOLS["ship:build"]


def test_the_users_entry_replaces_the_rules(monkeypatch):
    monkeypatch.setitem(chief.CFG, "phase_tools", {"document:build": {"allow": ["Bash(ls:*)"]}})
    assert chief.tools_for_step(STEP, "document")[0] == ["Bash(ls:*)"]


@pytest.mark.parametrize("name,ok", [("fine", True), ("with,comma", False), ("x" * 190, False)])
def test_a_path_that_cannot_be_a_rule_is_a_reason(monkeypatch, name, ok):
    monkeypatch.setattr(chief, "HOME", Path("/data") / name)
    assert chief.diagram_rules_ok() is ok


def test_its_rules_never_allow_a_push():
    allow, deny = chief.tools_for_step(STEP, "document")
    assert chief.NO_PUSH in chief.fixed_deny(allow, deny) and not any("git" in a.split("archify.py")[-1] for a in allow)


@pytest.mark.parametrize("lang", ("en", "pt"))
def test_the_rule_matches_the_command_in_the_prompt(tmp_path, lang):
    fs = Features(tmp_path, None, lambda w: True, document_command=chief.diagram_command)
    text = fs._task({**request(), "lang": lang}, "")
    for rule in chief.tools_for_step(STEP, "document")[0]:
        assert rule[len("Bash("):-len(":*)")] + " --request sequence-login-1" in text


@pytest.mark.parametrize("lang,words", [("en", ("at most twice", "exit code 3", "exit code 4", "exit code 5", "do NOT change the diagram", "`en`")),
                                        ("pt", ("no máximo duas vezes", "código 3", "código 4", "código 5", "NÃO mexas no diagrama", "`pt-BR`"))])
def test_the_prompt_in_both_languages(tmp_path, lang, words):
    fs = Features(tmp_path, None, lambda w: True, document_command=lambda: "THE COMMAND")
    text = fs._task({**request(), "lang": lang}, "fix this")
    for x in (*words, "`sequence`", "login", "a" * 40, "THE COMMAND build --request sequence-login-1", str(fs._dir("sequence-login-1") / "source"), "fix this", "candidate.prev.json",
              "diagram.json", "questions.json", "[BLOCKED]"):
        assert x in text, x
    assert "{" not in text.split("## ")[2].split("[{")[0]


def test_a_subject_with_braces_is_kept_as_written(tmp_path):
    fs = Features(tmp_path, None, lambda w: True)
    assert "{x} {{y}} %s" in fs._task(request(subject="{x} {{y}} %s"), "")
    assert "no subject" in fs._task(request(subject="", kind="architecture"), "")


def test_the_exception_wins_and_without_it_the_build_model_is_used(monkeypatch):
    monkeypatch.setitem(chief.CFG, "phase_models", {"build": "sonnet"})
    assert chief.route_step(STEP, "", "document")[0] == "sonnet"
    monkeypatch.setitem(chief.CFG, "phase_models", {"build": "sonnet", "document:build": "opus"})
    assert chief.route_step(STEP, "", "document")[0] == "opus"


def test_only_a_diagram_checked_as_it_is_now_passes_the_gate(tmp_path):
    run = lambda **checked: gates.run("document_verified", {}, gates.GateCtx(tmp_path, checked=checked)).code  # noqa: E731
    assert run() == run(candidate="", html="") == "missing"
    (tmp_path / "check").mkdir()
    (tmp_path / "candidate.json").write_text("{}", encoding="utf-8")
    (tmp_path / "check" / "diagram.html").write_text("page", encoding="utf-8")
    proof = {"candidate": gates.file_sha(tmp_path / "candidate.json"), "html": gates.file_sha(tmp_path / "check" / "diagram.html")}
    assert run(**proof) == "ok"
    (tmp_path / "document-check.json").write_text(json.dumps(proof), encoding="utf-8")
    assert run() == "missing"                                             # a file the worker can write proves nothing
    for name in ("candidate.json", "check/diagram.html"):
        old = (tmp_path / name).read_text(encoding="utf-8")
        (tmp_path / name).write_text("other", encoding="utf-8")
        assert run(**proof) == "missing"
        (tmp_path / name).write_text(old, encoding="utf-8")


def test_the_prompt_is_a_known_reference():
    assert "builtin:document.build" in prompt_refs.REFS and "builtin:document.plancheck" not in prompt_refs.REFS
