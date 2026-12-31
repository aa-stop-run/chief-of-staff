"""`chief.py doctor`: reports what the machine has and what is missing, without changing anything."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402
import install  # noqa: E402


class Fake:
    """Pretend which programs exist: name -> (version line, help text)."""

    def __init__(self, tools):
        self.tools = tools

    def which(self, name):
        return f"/bin/{name}" if name in self.tools else None

    def run(self, cmd, **kw):
        tool, arg = cmd[0], cmd[1] if len(cmd) > 1 else ""
        version, help_text = self.tools.get(tool, ("", ""))
        out = help_text if arg == "--help" else version
        return subprocess.CompletedProcess(cmd, 0, out, "")


def checks(monkeypatch, tools):
    fake = Fake(tools)
    monkeypatch.setattr(chief.shutil, "which", fake.which)
    monkeypatch.setattr(chief.subprocess, "run", fake.run)
    return {c["name"]: c for c in chief.doctor_checks()}


FULL = {"git": ("git version 2.45.0", ""), "claude": ("2.1.319 (Claude Code)", "  --bg, --background  Start the session in the background"),
        "gh": ("gh version 2.60.0", ""), "node": ("v24.0.0", "")}


def test_a_complete_machine_has_no_failures(monkeypatch):
    c = checks(monkeypatch, FULL)
    assert {k: v["level"] for k, v in c.items() if k in ("Python", "git", "Claude Code", "GitHub CLI (gh)", "Node.js")} == {
        "Python": "ok", "git": "ok", "Claude Code": "ok", "GitHub CLI (gh)": "ok", "Node.js": "ok"}
    assert "2.1.319" in c["Claude Code"]["detail"]


def test_missing_required_tools_fail_with_an_install_hint(monkeypatch):
    c = checks(monkeypatch, {"gh": FULL["gh"]})
    assert c["git"]["level"] == "fail" and "git-scm.com" in c["git"]["hint"]
    assert c["Claude Code"]["level"] == "fail" and "background" not in c["Claude Code"]["hint"] and c["Claude Code"]["hint"]


def test_optional_tools_only_warn(monkeypatch):
    c = checks(monkeypatch, {k: FULL[k] for k in ("git", "claude")})
    assert c["GitHub CLI (gh)"]["level"] == "warn" and c["Node.js"]["level"] == "warn"


def test_a_claude_without_background_sessions_fails(monkeypatch):
    c = checks(monkeypatch, {**FULL, "claude": ("1.0.0 (Claude Code)", "  --model <model>")})
    assert c["Claude Code"]["level"] == "fail" and "--bg" in c["Claude Code"]["detail"]


# ---- the workers of model profiles
def _profile_warnings(monkeypatch, version, settings="/u/q.json"):
    monkeypatch.setitem(chief.CFG, "model_profiles", {"qwen": {"settings": settings}} if settings else {})
    fake = Fake({**FULL, "claude": (version, FULL["claude"][1])})
    monkeypatch.setattr(chief.shutil, "which", fake.which)
    monkeypatch.setattr(chief.subprocess, "run", fake.run)
    got = [c for c in chief.doctor_checks() if c["name"] == "Model profiles"]
    assert {c["level"] for c in got} <= {"warn"} and all(c["hint"] for c in got)
    return [c["detail"] for c in got]


@pytest.mark.parametrize("version,old", [("2.1.313 (Claude Code)", True), ("1.9.400 (Claude Code)", True), ("a strange answer", True),
                                         ("2.1.314 (Claude Code)", False), ("2.2.0 (Claude Code)", False), ("3.0.0", False)])
def test_an_old_claude_warns_only_with_profiles(monkeypatch, version, old):
    got = _profile_warnings(monkeypatch, version)
    assert len(got) == old and all("2.1.314" in d and version.split()[0] in d for d in got)
    assert _profile_warnings(monkeypatch, version, settings=None) == []


def test_a_profile_file_that_cannot_be_protected_is_said(monkeypatch):
    (got,) = _profile_warnings(monkeypatch, "2.1.358 (Claude Code)", "/u/a,b.json")
    assert "«qwen»" in got and "/u/a,b.json" in got


def test_the_provider_environment_is_reported_by_name_never_by_value(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://user:secret@gateway.example/v1")
    monkeypatch.setenv("ANTHROPIC_MODEL", "my-model")
    detail = checks(monkeypatch, FULL)["Model / provider"]["detail"]
    assert "ANTHROPIC_BASE_URL" in detail and "ANTHROPIC_MODEL" in detail and "secret" not in detail and "gateway.example" not in detail


def test_the_command_exits_non_zero_when_something_required_is_missing(monkeypatch, capsys):
    checks(monkeypatch, {})
    with pytest.raises(SystemExit) as e:
        chief.cmd_doctor(None)
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "[FAIL] git" in out and "Something required is missing" in out


def test_the_command_says_how_to_start_when_everything_is_there(monkeypatch, capsys):
    checks(monkeypatch, FULL)
    chief.cmd_doctor(None)
    assert "Ready. Start the dashboard with: python app/server.py" in capsys.readouterr().out


# ---- installs without a verification
def _projects(monkeypatch, tmp_path, install_entries):
    """A home with one project of each kind; returns the home."""
    root = tmp_path / "repos"
    for name, compose in (("Comp", True), ("Cmd", False), ("Own", True), ("Code", False), ("Bad", True), ("Chief", True),
                          ("NoGit", True)):
        d = root / name
        d.mkdir(parents=True)
        if name != "NoGit":
            (d / ".git").mkdir()
        if compose:
            (d / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    (home_dir / "projects.json").write_text(json.dumps({"install": install_entries}), encoding="utf-8")
    monkeypatch.setattr(chief, "HOME", home_dir)
    monkeypatch.setattr(chief, "CFG", {**chief.CFG, "roots": [str(root)], "extras": [], "ignore": [], "hide_domains": []})
    monkeypatch.setattr(chief, "hubs", lambda: [])
    monkeypatch.setattr(install.home, "APP_ROOT", root / "Chief")
    return home_dir


ENTRIES = {"Cmd": {"command": ["./up.sh"]}, "Own": {"verify": {"command": "curl x"}}, "Bad": {"verify": "nope"},
           "NoGit": {"command": ["./up.sh"]}}


def _listed():
    return {c["name"].split(": ")[1]: c for c in chief.doctor_checks() if c["name"].startswith("Install verification")}


def test_installs_without_a_verify_are_listed(monkeypatch, tmp_path, capsys):
    _projects(monkeypatch, tmp_path, ENTRIES)
    monkeypatch.setattr(chief.shutil, "which", Fake(FULL).which)
    monkeypatch.setattr(chief.subprocess, "run", Fake(FULL).run)
    got = _listed()
    assert sorted(got) == ["Bad", "Cmd", "Comp"] and {c["level"] for c in got.values()} == {"warn"}
    assert got["Comp"]["detail"].startswith("only the default one") and got["Cmd"]["detail"].startswith("none:")
    assert "invalid" in got["Bad"]["detail"] and "refused" in got["Bad"]["hint"]
    example = json.loads("{" + got["Comp"]["hint"].split(": ", 1)[1] + "}")
    assert install.config_for({"install": example}, "Comp")[1] == ""
    assert install.VERIFY_EXAMPLE in got["Cmd"]["hint"]
    chief.cmd_doctor(None)                                       # warnings only: it does not exit with an error
    assert "Install verification: Comp" in capsys.readouterr().out


def test_a_hand_edit_counts_at_once(monkeypatch, tmp_path):
    home_dir = _projects(monkeypatch, tmp_path, ENTRIES)
    assert "Cmd" in _listed()
    fixed = {**ENTRIES, "Cmd": {"command": ["./up.sh"], "verify": {"command": "curl x"}}}
    (home_dir / "projects.json").write_text(json.dumps({"install": fixed}), encoding="utf-8")
    assert "Cmd" not in _listed()


def test_an_unreadable_projects_json_is_said(monkeypatch, tmp_path):
    home_dir = _projects(monkeypatch, tmp_path, ENTRIES)
    (home_dir / "projects.json").write_text('{"install": {', encoding="utf-8")
    got = [c for c in chief.doctor_checks() if c["name"].startswith("Install verification")]
    assert [c["level"] for c in got] == ["warn"] and got[0]["detail"].startswith("projects.json cannot be read")


@pytest.mark.parametrize("config,where", [({}, 'Add to projects.json: "install": {"Comp": {'),
                                          ({"install": ENTRIES}, 'Add inside "install" in projects.json: "Comp": {'),
                                          ({"install": {"Comp": {}}}, 'Add to its install entry in projects.json: "verify"')])
def test_the_hint_never_replaces_what_is_configured(monkeypatch, tmp_path, config, where):
    home_dir = _projects(monkeypatch, tmp_path, {})
    (home_dir / "projects.json").write_text(json.dumps(config), encoding="utf-8")
    assert _listed()["Comp"]["hint"].startswith(where)


def test_archify_missing_changed_and_ready(monkeypatch, tmp_path):
    import archify
    monkeypatch.setattr(chief, "HOME", tmp_path)
    c = checks(monkeypatch, FULL)["Archify"]
    assert c["level"] == "warn" and "archify install" in c["hint"] and "not installed" in c["detail"]
    copy = archify.folder(tmp_path)
    (copy / "bin").mkdir(parents=True)
    (copy / "bin" / "archify.mjs").write_text("//\n", encoding="utf-8")
    c = checks(monkeypatch, FULL)["Archify"]
    assert c["level"] == "warn" and "archify install" in c["hint"] and "not the pinned version" in c["detail"]
    monkeypatch.setattr(archify, "TREE_HASH", archify.tree_hash(copy))
    assert checks(monkeypatch, FULL)["Archify"]["level"] == "ok"
    c = checks(monkeypatch, {k: FULL[k] for k in ("git", "claude")})          # without Node: that is the Node line's warning
    assert c["Archify"]["level"] == "ok" and c["Node.js"]["level"] == "warn" and "code analysis" in c["Node.js"]["hint"]


def test_chrome_is_only_a_warning(monkeypatch):
    import archify
    monkeypatch.setattr(archify, "chrome", lambda: "")
    c = checks(monkeypatch, FULL)["Chrome (diagrams)"]
    assert c["level"] == "warn" and "code analysis" in c["hint"]
    monkeypatch.setattr(archify, "chrome", lambda: "/opt/chrome")
    c = checks(monkeypatch, FULL)["Chrome (diagrams)"]
    assert (c["level"], c["detail"]) == ("ok", "/opt/chrome")
