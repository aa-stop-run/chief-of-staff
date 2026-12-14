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
    ({"opt": {"0": ["Red"]}}, None),                                                                     # one of two answered
    ({"opt": {"0": ["Red"], "1": ["S", "M"]}}, {"Colour?": "Red", "Sizes?": "S, M"}),
    ({"opt": {"0": ["Blue"]}, "note": {"0": " a dark one ", "1": "none of them"}}, {"Colour?": "Blue — a dark one", "Sizes?": "none of them"}),
])
def test_every_question_needs_an_option_or_words(draft, want):
    assert call(f"askAnswers({js(Q)},{js(draft)})") == want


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
    for raw in ("${k.what}", "${k.why}", "${a.title}", "${o.label}", "${o.description}", "${q.question}", "${k.tool}", "${a.name}", "${a.worker}"):
        assert raw not in body
