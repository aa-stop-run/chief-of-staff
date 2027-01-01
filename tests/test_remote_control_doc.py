"""The two files that docs/reference/running.md gives to copy for Remote Control: they must work as written, for anyone."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import procs  # noqa: E402

UNIT = "claude-remote-control.service"
OPTIONS = "--spawn same-dir --capacity 4 --permission-mode default --settings {home}/.config/claude-remote-control/settings.json"


def _section() -> str:
    text = (ROOT / "docs" / "reference" / "running.md").read_text(encoding="utf-8")
    return text.split("\n## Remote Control", 1)[1].split("\n## ", 1)[0]


def _block(lang: str) -> str:
    return re.search(rf"```{lang}\n(.*?)```", _section(), re.S).group(1)


def _unit() -> list:
    """Every setting, in order and with repeats: systemd adds up a repeated Environment= and a second ExecStart= is not ignored."""
    return [tuple(line.split("=", 1)) for line in _block("ini").splitlines() if "=" in line and not line.startswith("#")]


def _bullet(start: str) -> str:
    return next(line for line in _section().splitlines() if line.startswith(start))


def test_the_service_removes_the_account_and_every_service_variable():
    removed = [value for key, value in _unit() if key == "UnsetEnvironment"]
    assert len(removed) == 1 and set(removed[0].split()) == {"CLAUDE_CONFIG_DIR", *procs.SERVICE_VARS}


def test_the_service_has_exactly_the_agreed_settings_and_no_other():
    assert [pair for pair in _unit() if pair[0] != "UnsetEnvironment"] == [
        ("Description", "Claude Remote Control (Chief)"),
        ("WorkingDirectory", "<Chief folder>"),
        ("ExecStart", "%h/.local/bin/claude remote-control " + OPTIONS.format(home="%h")),
        ("Environment", "PATH=%h/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
        ("Restart", "always"),
        ("RestartSec", "60"),
        ("KillMode", "process"),
        ("WantedBy", "default.target"),
    ]


def test_the_trial_runs_with_the_same_options_as_the_service():
    commands = re.findall(r"`([^`]*claude remote-control [^`]*)`", _section().split("```")[-1])
    assert commands == ["env -u CLAUDE_CONFIG_DIR claude remote-control " + OPTIONS.format(home="~")]


def test_the_phone_settings_ask_first_and_protect_themselves():
    assert json.loads(_block("json")) == {"permissions": {
        "ask": [f"Bash({c} *)" for c in ("python", "python3", "git add", "git commit", "git push")],
        "deny": ["Edit(~/.config/claude-remote-control/**)"],
    }}


def test_the_permissions_are_checked_again_on_the_installed_service():
    check = _bullet("- Permissions")
    assert "`git add`" in check and "came back" in check and "new one" in check and "disable --now" in check
    for moment in ("- Restart:", "- Crash:", "- Reboot,"):
        assert "permissions check" in _bullet(moment)


def test_the_section_says_what_the_deny_rule_does_not_cover():
    limits = _bullet("The `deny` rule")
    assert "edit tools" in limits and "service file" in limits and "Do not approve" in limits


def test_the_section_names_no_person_folder_or_account():
    assert not re.search(r"/home/|/Users/|[A-Za-z]:\\|Conta \d|\S+@\S+\.\S+", _section())


@pytest.mark.skipif(not (shutil.which("systemd-analyze") and os.environ.get("XDG_RUNTIME_DIR")), reason="needs systemd and a user session")
def test_systemd_accepts_the_service_once_filled_in(tmp_path):
    claude = tmp_path / ".local" / "bin" / "claude"
    claude.parent.mkdir(parents=True)
    claude.write_text("#!/bin/sh\n", encoding="utf-8")
    claude.chmod(0o755)
    unit = tmp_path / UNIT
    unit.write_text(_block("ini").replace("<Chief folder>", str(tmp_path)).replace("%h", str(tmp_path)), encoding="utf-8")
    r = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and UNIT not in r.stdout + r.stderr, r.stderr      # an unknown key is only a warning: exit code 0


def test_claude_md_sends_code_changes_to_a_request_and_stays_small():
    text = (ROOT / "CLAUDE.md").read_bytes()
    assert len(text) < 10_000 and re.search(rb"Remote Control.*request", text)
