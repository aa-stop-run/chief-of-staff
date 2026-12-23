"""A project's own command in projects.json (`install`, `tests`): one validation, with each key's own limits."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import install  # noqa: E402
import junction  # noqa: E402
import projcommand  # noqa: E402

LIMITS = {"install": (install.COMMAND_TIMEOUT, install.MAX_TIMEOUT), "tests": (junction.TEST_TIMEOUT, junction.MAX_TEST_TIMEOUT)}


def entry(key, **raw):
    return projcommand.entry_for({key: {"P": {"command": "run suite", **raw}}}, key, "P", *LIMITS[key])


def test_limits_per_key():
    assert entry("tests", timeout=7200) == ({"command": ["run", "suite"], "timeout": 7200}, "")
    assert entry("install", timeout=7200)[0] == {} and "3600" in entry("install", timeout=7200)[1]
    for key, default in (("install", 900), ("tests", 3600)):
        assert entry(key)[0]["timeout"] == default
        for bad in (7201, 9, True, "60"):
            got, why = entry(key, timeout=bad)
            assert got == {} and f"the {key} entry of this project" in why


def test_the_install_uses_the_shared_validation():
    cfg = {"install": {"P": {"command": "x", "timeout": 5}}}
    assert install.config_for(cfg, "P") == projcommand.entry_for(cfg, "install", "P", *LIMITS["install"])


def test_a_command_is_a_string_or_a_list_of_strings():
    def of(command):
        return projcommand.entry_for({"tests": {"P": {"command": command}}}, "tests", "P", 60, 60)
    assert of(["bash", "-c", "a && b"])[0]["command"] == ["bash", "-c", "a && b"]
    for bad in ("", "  ", [], ["a", 1], ["a", ""], None, "echo 'open"):
        got, why = of(bad)
        assert got == {} and why


@pytest.mark.parametrize("cfg", [{}, {"tests": []}, {"tests": {}}, {"tests": {"Other": {"command": "x"}}}, None])
def test_no_entry_is_not_an_error(cfg):
    assert projcommand.entry_for(cfg, "tests", "P", 60, 60) == ({}, "")
