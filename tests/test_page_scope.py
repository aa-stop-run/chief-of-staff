"""The card says when a request was joined into another, waits for another to be integrated, or has scope added."""
import json

import pytest

from test_i18n import _pt_dict
from test_page_review import SRC, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

BY = {"x": {"id": "x", "title": "Login"}, "y": {"id": "y", "title": "Perfil"}}


def line(f, lang="en"):
    return call(f"scopeLine({json.dumps(f)},{json.dumps(BY)},{json.dumps(lang)})")


@pytest.mark.parametrize("lang,text", [("en", "Joined into «Login»"), ("pt", "Juntado a «Login»")])
def test_a_joined_request_says_where_and_offers_to_recreate(lang, text):
    assert line({"joined_into": "x"}, lang) == {"text": text, "action": "recreate"}


def test_a_recreated_request_does_not_offer_it_again():
    assert line({"joined_into": "x", "recreated_as": "n"})["action"] is None


@pytest.mark.parametrize("lang,text", [("en", "Waiting for «Login», «Perfil» to be integrated"), ("pt", "À espera de «Login», «Perfil» ser integrado")])
def test_a_held_request_names_what_it_waits_for_and_can_start_now(lang, text):
    f = {"held": True, "hold": "scope", "follows": ["x", "y"]}
    assert line(f, lang) == {"text": text, "action": "start-now"}


@pytest.mark.parametrize("lang,text", [("en", "Scope added, applied when this phase ends"), ("pt", "Âmbito acrescentado, entra quando a fase acabar")])
def test_a_request_with_added_scope_says_so_without_a_button(lang, text):
    assert line({"pending_additions": ["more"]}, lang) == {"text": text, "action": None}


def test_nothing_to_say_and_a_part_hold_is_not_a_scope_hold():
    assert line({}) is None
    assert line({"held": True, "follows": ["x"]}) is None


def test_a_missing_id_shows_the_id():
    assert line({"joined_into": "zz"})["text"] == "Joined into «zz»"


def test_the_buttons_are_translated_and_post_to_the_routes():
    pt = _pt_dict()
    assert pt["Create as an independent request"] == "Criar como pedido independente" and pt["Start now"] == "Começar já"
    assert 'act==="recreate"&&!armed' in SRC and 'act==="start-now"&&!armed' in SRC


def test_the_closed_list_forwards_the_scope_buttons():
    # a joined request is cancelled, so its card lives in #featsDone: the click must reach featClick
    h = next(x for x in SRC.splitlines() if x.startswith('$("featsDone").addEventListener("click",e=>{if(e.target.closest("[data-act=\'ask\']'))
    assert "[data-act='recreate']" in h and "[data-act='start-now']" in h and "featClick(e)" in h
