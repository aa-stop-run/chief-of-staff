"""A request whose worker is stopped does not say «Working» (app/index.html, run with node; scripts/projectview.py)."""
import json
import subprocess

import pytest

import projectview
from test_page_api_retry import card, cut, line
from test_page_mobile import SRC, node

PAUSED = {"until": "2027-01-04T01:00:00", "kind": "weekly", "auto": False}


def label(f, lang="en"):
    code = "\n".join([cut("const PT = {", "\n};") + "\n};", f"const LANG={json.dumps(lang)};", cut("const tt=(en,v)", "\n"),
                      cut("const ST_LABEL=", "\n"), cut("const W_LABEL=", "\n"), cut("const stuckOf=", "\n"), cut("const stLabel=", "\n"),
                      f"console.log(JSON.stringify([stuckOf({json.dumps(f)}),stLabel({json.dumps(f)})]))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@node
@pytest.mark.parametrize("extra,want", [
    ({"worker_state": "blocked"}, ["blocked", "Blocked"]),
    ({"worker_state": "blocked", "paused": PAUSED}, ["paused", "Paused"]),
    ({"worker_state": "working"}, ["", "Working"]),
    ({"worker_state": "idle"}, ["", "Working"]),                          # a sub-agent it started may still be running
    ({"worker_state": "blocked", "queued": True}, ["", "Working"]),       # the worker is the previous phase's
    ({"worker_state": "blocked", "status": "awaiting"}, ["", "To decide"]),
    ({"worker_state": "blocked", "status": "failed", "paused": PAUSED}, ["", "Failed"])])
def test_the_label_follows_the_worker(extra, want):
    assert label(card(**extra)) == want


@node
def test_the_labels_are_translated():
    assert label(card(), "pt")[1] == "Bloqueado" and label(card(paused=PAUSED), "pt")[1] == "Em pausa"


@node
def test_a_card_paused_by_a_limit_does_not_say_it_waits_for_you():
    html = line(card(paused=PAUSED))
    assert "stopped by a usage limit" in html and "waiting for you" not in html and "claude attach w1" in html


def test_the_card_and_the_projects_page_use_it():
    assert "stLabel(f)" in cut("function featCard(f)", "\n}") and "stLabel(r)" in cut("function pjReqRow(r)", "\n}")
    assert ".feat[data-stuck] .fst" in SRC


def test_the_projects_page_knows_the_worker_is_stopped():
    row = projectview.requests_view("Alfa", [{**card(), "project": "Alfa", "title": "x", "paused": PAUSED, "queued": False}])["open"][0]
    assert (row["worker_state"], row["paused"], row["queued"]) == ("blocked", True, False)
