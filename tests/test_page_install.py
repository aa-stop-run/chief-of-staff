"""«Install on this server» on a project page and on an integrated card: the pure helpers that decide what is offered."""
import json

import pytest

from test_page_projects import HTML, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

SRC = HTML.read_text(encoding="utf-8")


def view(ins, plan=None):
    return call(f"installView({json.dumps(ins)},{json.dumps(plan)})")


def ins(method="compose", busy=None):
    return {"method": method, "command": "", "error": "", "busy": busy, "last": None}


def test_not_a_git_project_means_no_block():
    assert view(None) is None


@pytest.mark.parametrize("method,word", [("compose", "docker compose up -d --build"), ("command", "install command"), ("", "only updates the code")])
def test_the_block_says_how_the_project_is_installed(method, word):
    assert word in view(ins(method))["how"]


def test_first_the_plan_then_the_confirmation():
    v = view(ins())
    assert v["canPlan"] and not v["canGo"]
    v = view(ins(), {"ok": True, "expect": {}})
    assert not v["canPlan"] and v["canGo"]


def test_a_plan_with_problems_cannot_be_confirmed():
    v = view(ins(), {"ok": False, "problems": ["diverged"]})
    assert not v["canGo"] and not v["canPlan"]


def test_nothing_is_offered_while_installing():
    v = view(ins(busy="compose"), {"ok": True})
    assert v["busy"] == "compose" and not v["canPlan"] and not v["canGo"]


def test_only_an_integrated_request_offers_to_install():
    assert call('wasIntegrated({"history":[{"event":"committed"},{"event":"integrated"}]})') is True
    assert call('wasIntegrated({"history":[{"event":"committed"}]})') is False


def test_the_page_sends_the_confirmed_plan_and_never_a_command():
    body = SRC[SRC.index("async function installAction"):SRC.index("async function dockerAction")]
    assert "expect:PJ.install.expect" in body and "command" not in body.replace("confirm", "")
