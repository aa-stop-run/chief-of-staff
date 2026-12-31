"""«Worker waiting for you» only for a worker its request still waits for: one that finished its phase, or that another replaced, is not."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from alerts import Alerts  # noqa: E402

W = {"id": "w1", "name": "x-spec", "project": "Alfa", "request": "r-1", "state": "blocked"}


def req(**kw):
    return {"id": "r-1", "title": "Login", "project": "Alfa", "status": "working", "worker_id": "w1", **kw}


def keys(worker, features, asks=()):
    return [i[0] for i in Alerts.items([worker], features, asks) if i[1] == "blocked"]


def test_the_worker_a_request_waits_for_is_said():
    assert keys(W, [req()]) == ["blocked:w1"]


@pytest.mark.parametrize("features", [
    [req(status="awaiting")],                       # its phase is written: the decision is on the card
    [req(worker_id="w2")],                          # another worker took over
    [req(verifying=True)],                          # a diagram delivered: the server is checking it
    [req(status="done")], []])                      # closed
def test_one_nobody_waits_for_is_not(features):
    assert keys(W, features) == []


def test_a_question_to_the_worker_counts_while_it_has_no_answer():
    qa = {"worker_id": "w1", "status": "working"}
    assert keys(W, [req(status="awaiting", worker_id="w2", qa=[qa])]) == ["blocked:w1"]
    assert keys(W, [req(status="awaiting", worker_id="w2", qa=[{**qa, "status": "answered"}])]) == []


def test_what_a_worker_really_asks_is_always_said():
    ask = {"id": "a1", "worker": "w1"}
    assert keys(W, [req(status="awaiting")], [ask]) == ["ask:a1"]


def test_a_worker_without_a_request_is_said():
    assert keys({k: v for k, v in W.items() if k != "request"}, []) == ["blocked:w1"]
