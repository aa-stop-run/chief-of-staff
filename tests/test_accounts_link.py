"""`chief.py accounts link`: a second account uses the configuration of the first through links, never its login."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import accountlink  # noqa: E402
import chief  # noqa: E402

PRIVATE = (".credentials.json", ".claude.json", "daemon", "jobs", "sessions")


def can_link_files(tmp_path) -> bool:
    try:
        (tmp_path / "probe").symlink_to(tmp_path / "x")
    except OSError:
        return False
    (tmp_path / "probe").unlink()
    return True


@pytest.fixture
def folders(tmp_path):
    src, dst = tmp_path / "claude-1", tmp_path / "claude-2"
    for d in ("rules", "skills", "projects", "daemon", "jobs", "sessions"):
        (src / d).mkdir(parents=True)
    for f in ("settings.json", "CLAUDE.md", ".credentials.json", ".claude.json"):
        (src / f).write_text(f, encoding="utf-8")
    return src, dst


def test_links_what_exists(folders, tmp_path):
    src, dst = folders
    out = accountlink.link(src, dst)
    assert {"rules", "skills", "projects"} <= set(out["linked"]) and "hooks" not in out["linked"]
    (src / "rules" / "new.md").write_text("x", encoding="utf-8")
    assert (dst / "rules" / "new.md").is_file()
    files = {"settings.json", "CLAUDE.md"}
    if can_link_files(tmp_path):
        assert files <= set(out["linked"]) and (dst / "CLAUDE.md").read_text(encoding="utf-8") == "CLAUDE.md" and not out["failed"]
    else:                                                       # a Windows account without that permission: said, never copied
        assert set(out["failed"]) == files and not (dst / "CLAUDE.md").exists()


def test_never_links_what_is_the_accounts_own(folders):
    src, dst = folders
    accountlink.link(src, dst)
    assert not [n for n in PRIVATE if (dst / n).exists()] and not set(PRIVATE) & set(accountlink.SHARED)


def test_what_is_already_there_is_left_and_named(folders):
    src, dst = folders
    (dst / "rules").mkdir(parents=True)
    (dst / "rules" / "mine.md").write_text("mine", encoding="utf-8")
    (dst / "CLAUDE.md").write_text("mine", encoding="utf-8")
    out = accountlink.link(src, dst)
    assert set(out["kept"]) == {"rules", "CLAUDE.md"} and (dst / "CLAUDE.md").read_text(encoding="utf-8") == "mine"
    assert os.listdir(dst / "rules") == ["mine.md"]


def test_second_run_changes_nothing(folders):
    src, dst = folders
    first = accountlink.link(src, dst)
    second = accountlink.link(src, dst)
    assert not second["linked"] and set(second["already"]) == set(first["linked"]) and not second["kept"]
    assert accountlink.missing(src, dst) == first["failed"]


def test_missing_says_what_is_not_shared(folders):
    src, dst = folders
    assert accountlink.missing(src, dst) == ["settings.json", "CLAUDE.md", "rules", "skills", "projects"]


def args(**kw):
    return type("A", (), {"action": "show", "name": None, **kw})()


def test_the_command_links_only_an_account_with_its_own_folder(folders, monkeypatch, capsys):
    src, dst = folders
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(src))
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}, {"name": "Conta 2", "config_dir": str(dst)}])
    for name in ("Conta 1", "nobody", None):
        with pytest.raises(SystemExit):
            chief.cmd_accounts(args(action="link", name=name))
    chief.cmd_accounts(args(action="link", name="Conta 2"))
    out = capsys.readouterr().out
    assert "rules" in out and "claude" in out and (dst / "rules").exists()


def test_the_command_lists_the_accounts_or_says_how_to_set_them(monkeypatch, capsys):
    monkeypatch.setitem(chief.CFG, "accounts", None)
    chief.cmd_accounts(args())
    assert '"accounts"' in capsys.readouterr().out
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "A"}, {"name": "A"}])
    with pytest.raises(SystemExit) as e:
        chief.cmd_accounts(args())
    assert "«A»" in str(e.value)
    rows = [{"name": "Conta 1", "active": True, "logged_out": False, "blocked_in_s": None, "connected": False, "age_s": None, "windows": {}}]
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}])
    monkeypatch.setattr(chief, "plan_view", lambda: {"accounts": rows})
    chief.cmd_accounts(args())
    assert "Conta 1: can work (in use), no numbers yet" in capsys.readouterr().out


def test_doctor_says_what_is_wrong_with_the_accounts(folders, monkeypatch):
    src, dst = folders
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(src))

    def checks():
        return [c for c in chief.accounts_checks()]
    monkeypatch.setitem(chief.CFG, "accounts", None)
    assert checks() == []
    monkeypatch.setitem(chief.CFG, "accounts", "x")
    assert checks()[0]["level"] == "warn" and "list" in checks()[0]["detail"]
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}, {"name": "Conta 2", "config_dir": str(dst)}])
    monkeypatch.setattr(chief, "accounts_status", lambda fresh=False: [{"name": "Conta 1", "blocked_until": None, "logged_out": False},
                                                                       {"name": "Conta 2", "blocked_until": None, "logged_out": True}])
    got = checks()
    assert [c["level"] for c in got] == ["ok", "warn", "warn"]
    assert "logged out" in got[1]["detail"] and "projects" in got[2]["detail"] and "accounts link" in got[2]["hint"]
