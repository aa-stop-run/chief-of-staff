"""What a card and a question say when an API error stopped the worker (app/index.html), run with node and the page's own translations."""
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from test_page_mobile import SRC, node

LOST = "API Error: Connection lost <b>mid</b>-response."
WAIT = {"worker": "w1", "n": 2, "of": 4, "wait_s": 300, "text": LOST}
EVENTS = ["waiting after an API error", "restarted after an API error", "API restart failed", "API error: a retry does not help",
          "API error: not restarted again", "API error: not repeated, check what already ran",
          "usage limit: not repeated, check what already ran"]


def cut(start, end):
    i = SRC.index(start)
    return SRC[i:SRC.index(end, i)]


def run(expr, lang="en"):
    code = "\n".join([cut("const PT = {", "\n};") + "\n};", f"const LANG={json.dumps(lang)};", cut("const tt=(en,v)", "\n"), cut("const esc=s", "\n"),
                      "const S={alerts:[],attach:{}};const cp=s=>s,attachCmd=id=>'claude attach '+id,asksOf=()=>[],accountChip=()=>'',ago=()=>'now',fmtDuration=s=>Math.round(s/60)+'m',"
                      "md=s=>esc(s),fui=()=>({}),lastWords=()=>'',questionsFor=()=>({status:'none'}),relVerdictLabel=()=>'',"
                      "parseReview=()=>({verdict:'approved'}),VERDICT={approved:['Approved']},parseExecution=()=>'done',EXEC={};",
                      cut("const STG=", "const ST_LABEL="), cut("const attachMap=", "const accountChip"), cut("const apiWaitNote", "\n"),
                      cut("function apiErrorLine", "\nfunction statusLine"), cut("function statusLine", "\n// ---------- markdown"),
                      cut("function qaHtml", "\nfunction patchQa"), f"console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def card(**kw):
    return {"id": "r-1", "kind": "feature", "stage": "spec", "status": "working", "worker_id": "w1", "worker_state": "blocked",
            "history": [], "artifacts": {}, **kw}


def line(f, lang="en"):
    return run(f"statusLine({json.dumps(f)})", lang)


@node
@pytest.mark.parametrize("kind,stage", [("feature", "spec"), ("ship", "build"), ("release", "plan")])
def test_a_waiting_card_says_so_and_not_that_it_waits_for_you(kind, stage):
    html = line(card(kind=kind, stage=stage, api_wait=WAIT))
    assert "waiting to restart after an API error" in html and "waiting for you" not in html and "claude attach w1" in html


@node
def test_the_note_has_the_reason_the_try_and_the_wait():
    html = run(f"apiWaitNote({json.dumps(card(api_wait=WAIT))})")
    assert "try 2 of 4" in html and "5 min" in html and "&lt;b&gt;mid" in html and "<b>mid" not in html
    assert run(f"apiWaitNote({json.dumps(card())})") == ""


@node
@pytest.mark.parametrize("kind", ["final", "exhausted"])
def test_a_failed_card_shows_the_reason(kind):
    html = line(card(status="failed", api_error={"worker": "w1", "text": LOST, "kind": kind}))
    assert "stopped by an API error: API Error" in html and "<b>mid" not in html and "without writing the result" not in html


@node
def test_a_publication_or_promotion_says_to_check_first():
    html = line(card(kind="release", stage="review", status="failed", api_error={"worker": "w1", "text": LOST, "kind": "unsafe"}))
    assert "It was not repeated" in html and "closes that session" in html


@node
def test_a_restart_that_could_not_launch():
    html = line(card(status="failed", api_error={"worker": "w1", "text": "no claude", "kind": "launch"}))
    assert "the phase could not be restarted: no claude" in html


@node
def test_the_error_of_an_earlier_worker_is_not_the_reason():
    assert "without writing the result" in line(card(status="failed", worker_id="w2", api_error={"worker": "w1", "text": LOST, "kind": "final"}))


@node
def test_a_question_shows_its_wait_and_its_reason():
    q = {"n": 1, "q": "why?", "at": "x"}
    html = run(f"qaHtml({json.dumps(card(qa=[{**q, 'status': 'working', 'api_wait': WAIT}]))})")
    assert "try 2 of 4" in html and "Reading the work" not in html and "<b>mid" not in html
    html = run(f"qaHtml({json.dumps(card(qa=[{**q, 'status': 'failed', 'api_error': {'text': LOST, 'kind': 'final'}}]))})")
    assert "API Error" in html and "Ask again" in html and "<b>mid" not in html


@node
def test_everything_is_said_in_portuguese():
    assert "à espera para recomeçar depois de um erro da API" in line(card(api_wait=WAIT), "pt")
    assert "tentativa 2 de 4" in run(f"apiWaitNote({json.dumps(card(api_wait=WAIT))})", "pt")
    html = line(card(status="failed", api_error={"worker": "w1", "text": "x", "kind": "unsafe"}), "pt")
    assert "parou num erro da API" in html and "Não foi repetido" in html
    assert "não foi possível recomeçar a fase" in line(card(status="failed", api_error={"worker": "w1", "text": "x", "kind": "launch"}), "pt")
    assert all(run(f"{json.dumps(EVENTS)}.map(e=>tt(e)!==e)", "pt"))


@node
@pytest.mark.parametrize("hours,said", [(2, "resets in 120m"), (-1, "has reset"), (None, None)])
def test_a_publication_stopped_by_a_limit_says_to_check_first(monkeypatch, hours, said):
    monkeypatch.setenv("TZ", "Asia/Tokyo")          # the browser is in another time zone than the server
    until = hours and (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    f = card(kind="release", stage="review", status="failed", api_error={"worker": "w1", "text": "resets 3pm", "kind": "limit", "until": until})
    html = line(f)
    assert "stopped by a usage limit" in html and "It was not repeated" in html and "closes that session" in html
    assert "3pm" not in html and "API error" not in html and "restarts" not in html
    assert (said in html) if said else ("The limit" not in html)
    assert "Não foi repetido" in line(f, "pt") and "limite de utilização" in line(f, "pt")
