"""The card of a diagram's request (app/index.html), run with node and the page's own functions and translations."""
import json
import re
import subprocess

import pytest

from test_page_mobile import SRC, node

pytestmark = node
ASK = [{"id": "P1", "title": "t", "text": "q", "options": [{"label": "a"}, {"label": "b"}]}]


def cut(start, end):
    i = SRC.index(start)
    return SRC[i:SRC.index(end, i)]


def run(expr, lang="en"):
    code = "\n".join([cut("const PT = {", "\n};") + "\n};", f"const LANG={json.dumps(lang)};", cut("const tt=(en,v)", "\n"), cut("const esc=s", "\n"),
                      "const S={alerts:[],attach:{},projects:[]};const cp=s=>s,asksOf=()=>[],accountChip=()=>'',ago=()=>'now',md=s=>esc(s),_u={comment:'',qa:{},qs:[],fx:{},open:{}},"
                      "fui=()=>_u,lastWords=()=>'',relVerdictLabel=()=>'',parseReview=()=>({verdict:'approved'}),VERDICT={approved:['Approved']},parseExecution=()=>'done',"
                      "EXEC={},decideState=()=>({n:0,total:1,any:false}),questionsHtml=(i,q)=>'QS'+q.length,CHECKED={},planFixCount=()=>0,shipAuth=()=>'',"
                      "extractSection=()=>'',parseQuestions=()=>[],questionsStatus=()=>'none',landWords=()=>({});",
                      cut("// <routes>", "// </routes>"), cut("const attachCmd=", "\n"), cut("const canChangeKind=", "\n// «Split"), cut("const waits=", "\n// can this"), cut("const waitKey=", "\n"),
                      cut("const seenWaiting=", "\n"), cut("const STG=", "const W_LABEL="), cut("const attachMap=", "const accountChip"), cut("const apiWaitNote", "\n"),
                      cut("function apiErrorLine", "\nfunction statusLine"), cut("function statusLine", "\n// ---------- markdown"), cut("function questionsFor", "\n}\n") + "\n}\n",
                      cut("function execBanner", "\n}\n") + "\n}\n", cut("function actions(", "\nfunction threadHtml"), cut("function threadHtml", "\nfunction patchQa"), cut("function pmEdit(", "\n}\n") + "\n}\n",
                      cut("function kindSwitch", "\n}\n") + "\n}\n",
                      f"console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def card(status="awaiting", state=None, **kw):
    f = {"id": "r-1", "kind": "document", "stage": "build", "status": status, "worker_id": "w1", "worker_state": "idle", "title": "Sequence: Login", "history": [], "stages": ["build"],
         "artifacts": {"build": "report"}, "questions": [], "document": {"kind": "sequence", "subject": "Login", "commit": "c" * 40, "branch": "main"}, **kw}
    return {**f, "doc": {"worker": "w1", "state": state, "reason": kw.pop("reason", "the reason <b>x</b>")}} if state else f


def acts(f, lang="en"):
    return re.findall(r'data-act="([a-z-]+)"', run(f"actions({json.dumps(f)})", lang))


def line(f, lang="en"):
    return run(f"statusLine({json.dumps(f)})", lang)


def test_while_checking_only_cancel():
    f = card("working", "running", verifying=True)
    assert acts(f) == ["cancel"] and "Checking the diagram…" in line(f) and "A verificar o diagrama…" in line(f, "pt") and "waiting for you" not in line(f)
    assert run(f"[qaHtml({json.dumps(f)}),pmEdit({json.dumps(f)}),threadHtml({json.dumps(f)})]") == ["", "", ""]
    assert all(run(f"[qaHtml({json.dumps(card('working'))}),pmEdit({json.dumps(card('working'))})]"))


def test_checking_counts_neither_in_the_title_nor_in_notifications():
    f = card("working", "due", verifying=True)
    assert run(f"[waits({json.dumps(f)}),[...seenWaiting([{json.dumps(f)}])].length]") == [False, 0]
    assert run(f"[waits({json.dumps(card(state='error'))}),[...seenWaiting([{json.dumps(card(state='error'))}])].length]") == [True, 1]


def test_a_question_without_a_diagram_has_no_approve():
    f = card(questions=ASK)
    assert acts(f) == ["cancel", "revise"] and "QS1" in run(f"actions({json.dumps(f)})")
    old = card(state="refused", questions=ASK, worker_id="w2")               # what the last round was told is not about this worker
    assert acts(old) == ["cancel", "revise"] and "the reason" not in line(old)


def test_a_diagram_that_passed_can_be_opened_and_approved():
    f = card(state="passed", questions=ASK)
    assert acts(f) == ["dgmnew", "cancel", "revise", "approve"]
    assert "Open the new diagram" in run(f"actions({json.dumps(f)})") and "Abrir o diagrama novo" in run(f"actions({json.dumps(f)})", "pt")


def test_a_refused_diagram_says_why_and_cannot_be_approved():
    f = card(state="refused")
    assert acts(f) == ["cancel", "revise"] and "the reason &lt;b&gt;" in line(f) and "<b>x" not in line(f)


def test_when_the_check_could_not_run_it_can_be_repeated():
    f = card(state="error")
    assert acts(f) == ["verify-again", "cancel", "revise"] and "the reason" in line(f)
    assert "Verify again" in run(f"actions({json.dumps(f)})") and "Verificar outra vez" in run(f"actions({json.dumps(f)})", "pt")


def test_a_failed_one_says_what_was_refused_last():
    f = card("failed", refusal="two <arrows> cross")
    assert acts(f) == ["retry", "cancel"] and "two &lt;arrows&gt; cross" in line(f)


def test_none_of_the_panels_of_an_implementation():
    f = card(state="passed")
    assert run(f"[execBanner({json.dumps(f)}),kindSwitch({json.dumps(f)}),canFollowUp({json.dumps(card('done'))})]") == ["", "", False]
    done = line(card("done", "passed"))
    assert "feat/" not in done and "project's page" in done and "página do projeto" in line(card("done", "passed"), "pt")


def test_it_is_not_in_new_request_nor_in_pipelines():
    assert "document" not in cut("const PIPE_KINDS=", "\n") and "document" not in cut('<select id="nfKind">', "</select>")
    assert run("[KIND_LABEL.document,KIND_STG.document,KIND_NAME.document.build]") == ["Diagram", ["build"], "Diagram"]


@pytest.mark.parametrize("event", ["diagram verified", "diagram refused", "diagram fixes", "diagram check failed", "diagram kept", "diagram launch failed"])
def test_its_history_is_in_the_page_language(event):
    assert run(f"tt({json.dumps(event)})", "pt") != event


def test_every_new_word_has_a_translation():
    keys = set(re.findall(r'\btt\("([^"]+)"', cut("function documentLine", "\n}\n") + cut("function documentActions", "\n}\n")))
    assert len(keys) > 5
    for text in keys:
        assert run(f"tt({json.dumps(text)})", "pt") != text, text
