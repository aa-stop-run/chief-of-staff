"""The junction test on the card: what it says, which buttons it has, and when it counts as waiting for the user."""
import json
import re

import pytest

import junction
import projcommand
from test_i18n import _pt_dict
from test_page_review import SRC, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

NOW = "1000000"          # ms
REGION = SRC[SRC.index("// <junction>"):SRC.index("// </junction>")] if "// <junction>" in SRC else ""


def card(state=None, **kw):
    top = {k: kw.pop(k) for k in ("testing", "status", "landing") if k in kw}
    j = {"run": "r1", "state": state, "stale": False, "config_error": "", "into": "main", "into_head": "a" * 40, "branch_head": "b" * 40, **kw}
    testing = {"testing": True} if state in junction.TESTING else {}
    return {"id": "a", "kind": "fix", "stage": "review", "status": "done", "landing": "integrate", "title": "A", "history": [{"at": "2026-12-23T10:00:00"}],
            **testing, **top, **({"junction": j} if state else {})}


def view(f):
    return call(f"junctionView({json.dumps(f)},{NOW},t)")


def buttons(f):
    v = view(f)
    return [v[k] for k in ("canPlan", "canAgain", "canAnyway", "canCancel")]


@pytest.mark.parametrize("f,want", [
    (card(), [True, False, False, False]),
    (card("stale", stale=True, reason="moved"), [True, False, False, False]),
    (card("failed", stale=True), [True, False, False, False]),
    (card("conflict", stale=True), [True, False, False, False]),
    (card("preparing"), [False, False, False, True]),
    (card("waiting"), [False, False, False, True]),
    (card("running", since=900), [False, False, False, True]),
    (card(testing=True), [False, False, False, True]),                       # the card's extras failed: it is still testing
    (card("passed"), [True, False, False, False]),
    (card("failed"), [False, True, True, False]),
    (card("not-run", reason="timeout"), [False, True, True, False]),
    (card("cancelled"), [False, True, True, False]),
    (card("failed", config_error="broken"), [False, True, False, False]),
    (card("conflict", files=["a.py"]), [False, False, False, False]),
])
def test_buttons_per_state(f, want):
    assert buttons(f) == want


def test_testing_is_not_a_decision():
    busy, back = json.dumps(card("running", since=900)), json.dumps(card("failed"))
    assert call(f"[waits({busy}),decides({busy}),waits({back}),decides({back})]") == [False, False, True, True]
    assert call(f"[needsYou({{features:[{busy}]}}),needsYou({{features:[{back}]}})]") == [0, 1]
    work = json.dumps({"id": "w", "status": "failed", "history": []})
    assert call(f"sortOpen([{busy},{work},{{...{back},id:'b'}}],0).map(f=>f.id)") == ["b", "w", "a"]
    assert call(f"[isOpen({busy}),landWords({busy}).status,landWords({back}).status]") == [True, "Testing", "To integrate"]


def test_a_request_in_done_has_the_same_buttons_and_is_no_decision():
    busy, back = card("running", since=900), card("failed")
    for f in (busy, back):
        del f["landing"]                                               # «Finish without integrating»
    assert buttons(busy) == [False, False, False, True] and buttons(back) == [False, True, True, False]
    assert call(f"[isOpen({json.dumps(busy)}),decides({json.dumps(busy)}),decides({json.dumps(back)})]") == [False, False, False]
    closed = SRC[SRC.index("function closedItem("):]
    assert 'f.testing?tt("Testing")' in closed[:closed.index("\n}\n")]          # said on the closed row too


def test_the_result_is_announced_once():
    before, busy, back = (json.dumps(card(s)) for s in (None, "running", "failed"))
    assert call(f"newlyWaiting([{busy}],seenWaiting([{before}])).length") == 0
    assert call(f"newlyWaiting([{back}],seenWaiting([{busy}])).length") == 1
    assert call(f"newlyWaiting([{back}],seenWaiting([{back}])).length") == 0
    assert "waitSeen=seenWaiting(fs)" in SRC


def test_the_card_says_the_numbers_the_failures_and_where_the_log_is():
    v = view(card("failed", code=1, numbers={"passed": 10, "failed": 2, "errors": 1, "skipped": 3}, failures=["a.py::t", "b.py::u"], more=4, log="/h/junction.log"))
    text = " ".join(v["lines"])
    assert v["warn"] and v["failures"] == ["a.py::t", "b.py::u"] and v["log"] == "/h/junction.log"
    assert "10 passed" in text and "2 failed" in text and "1 error" in text and "3 skipped" in text and "4 more" in text
    v = view(card("passed", code=0, numbers=None))
    assert not v["warn"] and "No test numbers could be read." in v["lines"]
    v = view(card("failed", code=137, reason="signal", numbers=None))
    assert any("137" in x and "killed" in x for x in v["lines"])


def test_every_reason_and_state_has_words():
    for reason in ("timeout", "worktree", "parents", "start", "killed", "restart", "internal"):
        assert view(card("not-run", reason=reason))["lines"][0] != view(card("not-run", reason="?"))["lines"][0], reason
    assert "no-such" in " ".join(view(card("not-run", reason="start", detail="no-such"))["lines"])
    assert "orphan" not in " ".join(view(card("not-run", reason="restart", detail="orphan"))["lines"])
    assert "a.py" in " ".join(view(card("conflict", files=["a.py"]))["lines"])
    assert "2 min" in view(card("running", since=850))["status"]
    assert view(card())["lines"] == [] and view(card("failed", stale=True))["lines"]


def test_the_words_are_translated():
    pt = _pt_dict()
    assert REGION
    used = {m.replace('\\"', '"') for m in re.findall(r'"((?:[^"\\]|\\.)*)"', REGION)}
    words = {u for u in used if " " in u.strip() or u[:1].isupper()}
    assert len(words) >= 20 and not sorted(w for w in words if w not in pt)
    assert {"Testing", "Junction test cancelled.", *(f"junction {e}" for e in (
        "test started", "test passed", "test failed", "test did not run", "test cancelled", "conflict", "test out of date")),
        "integrated despite the junction test"} <= set(pt)
    table = "const P=" + json.dumps(pt, ensure_ascii=False) + ";const p=(s,v={})=>(P[s]||s).replace(/\\{(\\w+)\\}/g,(m,k)=>k in v?v[k]:m);"
    why = [junction.CFG_UNREADABLE, junction.CFG_NOT_OBJECT, projcommand.invalid("tests", projcommand.NO_OBJECT),
           projcommand.entry_for({"tests": {"P": {"command": "x", "timeout": 1}}}, "tests", "P", 60, 7200)[1],
           projcommand.entry_for({"tests": {"P": {"command": ""}}}, "tests", "P", 60, 7200)[1]]
    import subprocess
    code = SRC[SRC.index("// <review>"):SRC.index("// </review>")] + table + f"console.log(JSON.stringify({json.dumps(why)}.map(e=>configErrorText(e,p))))"
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    got = json.loads(r.stdout)
    from i18n import translate
    assert got == [translate(w, "pt") for w in why] and not set(got) & set(why)


def test_nothing_integrates_without_the_plan_shown():
    body = SRC[SRC.index('if(act==="integrate"){'):SRC.index('if(act==="land-cancel")')]
    assert "expect:ui.plan.expect" in body and "ui.plan.expect.junction" in body           # «anyway» comes from the plan on screen
    assert body.count("confirm:true") == 1
    assert "Confirm and integrate despite the test" in SRC
    assert SRC.count(".plan.testing") + SRC.count("p.testing") >= 1 and SRC.count("takePlan(") >= 3      # «Integrate…» and «Accept and integrate…»


def test_the_text_from_the_server_is_escaped():
    block = SRC[SRC.index("function junctionHtml("):]
    block = block[:block.index("\n}\n")]
    for var in ("v.status", "v.log"):
        assert f"esc({var})" in block
    assert re.search(r"v\.lines\.map\(\w=>`[^`]*\$\{esc\(", block) and re.search(r"v\.failures\.map\(\w=>`[^`]*\$\{esc\(", block)
