"""«Docker services» on a project page: the pure helper that decides what the block says and which buttons it offers."""
import json

import pytest

from test_page_projects import HTML, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

SRC = HTML.read_text(encoding="utf-8")


def view(dk):
    return call(f"dockerView({json.dumps(dk)})")


def dk(running=0, total=3, available=True, busy=None, error="", last=None):
    return {"available": available, "running": running, "total": total, "busy": busy, "error": error, "last": last,
            "services": [], "file": "docker-compose.yml"}


def test_no_compose_file_means_no_block():
    assert view(None) is None


@pytest.mark.parametrize("running,state,up,stop", [(0, "stopped", True, False), (2, "partial", True, True), (3, "running", False, True)])
def test_buttons_follow_what_is_running(running, state, up, stop):
    v = view(dk(running=running))
    assert (v["state"], v["canUp"], v["canStop"]) == (state, up, stop)


def test_while_an_action_runs_no_button_is_offered():
    v = view(dk(running=1, busy="up"))
    assert v["state"] == "busy" and not v["canUp"] and not v["canStop"]


def test_while_docker_is_being_asked_no_button_is_offered():
    v = view({**dk(available=False, total=0), "checking": True})
    assert v["state"] == "checking" and not v["canUp"] and not v["canStop"]


def test_without_docker_the_block_explains_and_offers_nothing():
    v = view(dk(available=False, error="Docker is not installed on this machine", total=0))
    assert v["state"] == "error" and not v["canUp"] and not v["canStop"]


def test_an_empty_compose_file_offers_nothing():
    v = view(dk(total=0))
    assert not v["canUp"] and not v["canStop"]


def test_every_word_of_the_block_has_a_portuguese_translation():
    for text in ("Docker services", "Start", "Stop", "Starting…", "Stopping…", "{n} of {total} running", "Not running", "Checking Docker…",
                 "Start the services of this project with docker compose up -d? It may build images and recreate containers whose configuration changed; volumes are kept.",
                 "Stop every service of this project? The data is kept.",
                 "Last action", "failed", "done", "from docker compose in the project folder", "Starting the Docker services…",
                 "Stopping the Docker services…", "not created"):
        assert f"{json.dumps(text, ensure_ascii=False)}:" in SRC, text


def test_the_block_is_on_the_project_page_and_posts_only_up_or_stop():
    body = SRC[SRC.index("function pjDocker"):SRC.index("function projectHtml")]
    assert "dockerView(" in body and "data-dkact" in body
    handler = SRC[SRC.index("async function dockerAction"):]
    handler = handler[:handler.index("\n}\n")]
    assert '"/api/project/docker"' in handler and "armed(" in handler
    assert "pjDocker(d.docker)" in SRC


def test_services_from_another_folder_are_shown_without_buttons():
    v = view({**dk(running=0, available=False, error="Docker did not answer: x", total=0),
              "elsewhere": [{"name": "fcporto-tracker", "folder": "/home/u/docker/fcporto-tracker", "state": "running"}]})
    assert v["state"] == "elsewhere" and not v["canUp"] and not v["canStop"]


def test_a_long_error_wraps_inside_the_column():
    assert "white-space:normal" in SRC[SRC.index(".pjdk .pstt"):SRC.index(".pjdk .pstt") + 120]
    body = SRC[SRC.index("function pjDocker"):SRC.index("function pjInstall")]
    assert "pjerr" in body                    # the error is a wrapped paragraph, not a one-line pill
