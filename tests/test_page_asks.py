"""The page's side of «a worker asks you something»: what is sent back, and when the block is drawn again (run with node)."""
import json

import pytest
from test_page_review import SRC, call, pytestmark  # noqa: F401

Q = {"id": "a", "kind": "question", "questions": [{"question": "Colour?", "multi": False, "options": [{"label": "Red"}, {"label": "Blue"}]},
                                                   {"question": "Sizes?", "multi": True, "options": [{"label": "S"}, {"label": "M"}]}]}


def js(x):
    return json.dumps(x)


@pytest.mark.parametrize("draft,want", [
    ({}, None),
    ({"opt": {"0": [0]}}, None),                                                                         # one of two answered
    ({"opt": {"0": [0], "1": [0, 1]}}, {"0": {"options": [0], "note": ""}, "1": {"options": [0, 1], "note": ""}}),
    ({"opt": {"0": [1]}, "note": {"0": " a dark one ", "1": "none"}}, {"0": {"options": [1], "note": "a dark one"}, "1": {"options": [], "note": "none"}}),
])
def test_every_question_needs_an_option_or_words(draft, want):
    assert call(f"askAnswers({js(Q)},{js(draft)})") == want


def test_typed_words_survive_a_refresh_without_the_request():
    once = call("keepDrafts({a:{msg:'hi'}},new Set(),1000)")
    assert once["a"]["msg"] == "hi"
    assert call(f"keepDrafts({js(once)},new Set(['a']),5000)") == {"a": {"msg": "hi", "gone": None}}
    assert call(f"keepDrafts({js(once)},new Set(),1000+ASK_KEEP_MS)") == {}


def test_a_hidden_or_cut_command_needs_a_second_click():
    assert "(a.ask.cut||a.ask.hidden)&&!armed(" in SRC


def test_the_block_is_drawn_again_only_when_what_is_asked_changes():
    a = {"key": "ask:1", "kind": "blocked", "for_s": 5, "title": "T", "worker": "w", "ask": {"id": "1"}}
    assert call(f"asksKey([{js(a)}])") == call(f"asksKey([{js({**a, 'for_s': 99})}])")                   # typing is never interrupted by the clock
    assert call(f"asksKey([{js(a)}])") != call(f"asksKey([{js(a)},{js({**a, 'key': 'ask:2'})}])")
    assert call(f"asksKey([{js({'key': 'f', 'kind': 'failed'})}])") == call("asksKey([])")


def test_each_new_request_is_announced_once():
    a, b = {"key": "ask:1", "kind": "blocked"}, {"key": "ask:2", "kind": "blocked"}
    assert call(f"newAsks([{js(a)},{js(b)}],new Set(['ask:1'])).map(x=>x.key)") == ["ask:2"]


def test_what_a_worker_wrote_is_always_escaped():
    body = SRC[SRC.index("function askHtml("):SRC.index("function renderAsks(")]
    for raw in ("${k.what}", "${k.why}", "${k.also}", "${k.cwd}", "${a.title}", "${o.label}", "${o.description}", "${q.question}", "${k.tool}", "${a.name}", "${a.worker}"):
        assert raw not in body


def test_a_card_just_integrated_stays_on_top_for_its_install():
    """Its wait starts again when it is integrated, so it used to fall below everything else that waits."""
    def f(i, at, **kw):
        return {"id": i, "status": "done", "history": [{"at": at}], **kw}
    fs = [f("old", "2026-12-11T10:00:00", landing="integrate"), f("ask", "2026-12-12T10:00:00", status="awaiting"),
          f("just", "2026-12-14T12:30:20", landing="install")]
    assert call(f"sortOpen({json.dumps(fs)},Date.parse('2026-12-14T12:31:00')).map(x=>x.id)") == ["just", "old", "ask"]


def test_the_page_follows_the_card_after_accepting_and_after_integrating():
    assert SRC.count("followCard(id);") == 2 and 'tt("Integrated. What is left is to install it: see the card.")' in SRC
