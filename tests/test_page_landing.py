"""The request's card stays in the main list until its work is integrated and installed: the page's pure helpers and wiring."""
import json

import pytest

from test_i18n import _pt_dict
from test_page_review import SRC, call, pytestmark  # noqa: F401  (same node runner; skipped without node)


def js(f):
    return json.dumps({"id": "a", "kind": "fix", "stage": "review", "history": [{"at": "2026-12-14T10:00:00"}], **f})


@pytest.mark.parametrize("f,is_open", [({"status": "done", "landing": "integrate"}, True), ({"status": "done", "landing": "install"}, True),
                                       ({"status": "done"}, False), ({"status": "cancelled"}, False), ({"status": "awaiting"}, True),
                                       ({"status": "working"}, True)])
def test_a_card_is_open_until_it_lands(f, is_open):
    assert call(f"isOpen({js(f)})") is is_open


def test_a_card_to_land_is_a_decision_of_the_user():
    assert call(f"[decides({js({'status': 'done', 'landing': 'install'})}),decides({js({'status': 'done'})})]") == [True, False]
    assert call(f"needsYou({{features:[{js({'status': 'done', 'landing': 'integrate'})}]}})") == 1


def test_it_is_listed_with_the_cards_to_decide():
    fs = [{"id": "w", "status": "working", "history": []}, {"id": "f", "status": "failed", "history": []},
          {"id": "l", "status": "done", "landing": "integrate", "history": [{"at": "2026-12-14T09:00:00"}]},
          {"id": "a", "status": "awaiting", "history": [{"at": "2026-12-14T08:00:00"}]}]
    assert call(f"sortOpen({json.dumps(fs)},Date.parse('2026-12-14T12:00:00')).map(f=>f.id)") == ["a", "l", "f", "w"]


def test_each_missing_step_is_announced_once():
    one, two = js({"status": "done", "landing": "integrate"}), js({"status": "done", "landing": "install"})
    assert call(f"newlyWaiting([{one}],new Set(['a|review'])).length") == 1
    assert call(f"newlyWaiting([{two}],new Set([waitKey({one})])).length") == 1
    assert call(f"newlyWaiting([{two}],new Set([waitKey({two})])).length") == 0
    assert call(f"newlyWaiting([{js({'status': 'done'})}],new Set()).length") == 0


def test_the_words_of_each_step_are_translated():
    words = [call(f"landWords({js({'landing': s})})") for s in ("integrate", "install")]
    assert [(w["status"], w["skip"]) for w in words] == [("To integrate", "Finish without integrating"), ("To install", "Finish without installing")]
    pt = _pt_dict()
    assert all(text in pt for w in words for text in w.values())
    assert {"finished without integrating", "finished without installing", "installed"} <= set(pt)


@pytest.mark.parametrize("kind,stage,offered", [("feature", "review", True), ("fix", "review", True), ("maintenance", "review", True),
                                                ("analysis", "review", False), ("ship", "review", False), ("release", "review", False),
                                                ("fix", "build", False), ("fix", "plan", False)])
def test_accept_and_integrate_is_offered_on_the_last_phase_of_what_lands(kind, stage, offered):
    assert call(f"canAcceptAndIntegrate({js({'status': 'awaiting', 'kind': kind, 'stage': stage})},ST.{kind})") is offered


def test_a_rejected_push_is_told_apart_and_its_reason_is_kept():
    h = [{"event": "committed", "note": "abc"}, {"event": "integration failed", "note": "merged x; the push failed"}]
    assert call(f"landFailure({js({'history': h})})") == "merged x; the push failed"
    assert call(f"landFailure({js({'history': h + [{'event': 'integrated', 'note': ''}]})})") == ""


def test_nothing_is_installed_from_the_card_without_the_plan_that_was_shown():
    body = SRC[SRC.index('if(act==="land-install")'):SRC.index('if(act==="followup")')]
    assert "expect:ui.iplan.expect" in body and "confirm:true" in body
    skip = SRC[SRC.index('if(act==="land-skip")'):]
    assert "armed(b," in skip[:200]


def test_the_card_no_longer_sends_the_user_to_the_project_page_to_install():
    assert "wasIntegrated" not in SRC and "Opens the project page, where the plan is shown" not in SRC


def test_the_page_compares_no_status_where_a_card_to_land_would_be_missed():
    assert "filter(f=>!CLOSED.includes(f.status))" not in SRC and "filter(f=>CLOSED.includes(f.status))" not in SRC


@pytest.mark.parametrize("state,status", [("verify-failed", "Verification failed"), ("unfinished", "To verify"), ("unverified", "To verify")])
def test_the_words_after_a_failed_verification(state, status):
    w = call(f"landWords({js({'landing': 'install', 'land_state': state})})")
    assert w == {"status": status, "skip": "Finish anyway", "ask": "Finish this request although the installed project was not verified?"}
    pt = _pt_dict()
    assert pt["Verification failed"] == "Verificação falhada" and pt["To verify"] == "Por verificar" and pt["Finish anyway"] == "Terminar assim mesmo"
    assert w["ask"] in pt


def test_the_question_before_ending_it_follows_the_whole_card():
    skip = SRC[SRC.index('if(act==="land-skip")'):][:300]
    assert "find(x=>x.id===id)" in skip and "landWords({landing:" not in skip
