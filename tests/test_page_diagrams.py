"""«Diagrams and analysis» on a project page: what each document's line says and offers, and the dialog that opens it."""
import json
import re
import subprocess

import pytest

from test_page_projects import HTML, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

SRC = HTML.read_text(encoding="utf-8")
COMMIT = "0123456789abcdef" * 2 + "01234567"


def row(state="same", changed=0, passed=0, run=None, **kw):
    r = {"id": "a" * 16, "kind": "analysis", "lang": "py", "folder": "", "commit": COMMIT, "branch": "main", "at": 1000, "cost": 0, "files_n": 3, "removed": [],
         "fresh": {"state": state, "changed": changed, "passed": passed}, **kw}
    return {**r, "run": run} if run else r


def pending(run):
    return {"id": "b" * 16, "kind": "analysis", "lang": "ts", "folder": "web", "run": run}


def block(*rows, reason="", proposals=()):
    return {"reason": reason, "branch": "main", "langs": ["py", "ts", "java", "kotlin"], "proposals": list(proposals), "rows": list(rows)}


def cut(start, end):
    i = SRC.index(start)
    return SRC[i:SRC.index(end, i)]


def page(expr, lang="en"):
    """Run the page's own markup functions, with its translations."""
    code = "\n".join([cut("const PT = {", "\n};") + "\n};", f"const LANG={json.dumps(lang)};", cut("const tt=(en,v)", "\n"), cut("const esc=s", "\n"),
                      cut("function ago(iso", "\nconst _PHASES"), "const _fmt=(k)=>k;", cut("const agoS=", "\n"), cut("// <routes>", "// </routes>"),
                      "const PJ={open:{},dgm:{}};", cut("function pjBlock(", "\nfunction stageName"), cut("const DOC_GROUPS=", "\nfunction pjTools"),
                      f"console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def words(b, lang="en"):
    return page(f"dgmView({json.dumps(b)},tt).rows[0].words.map(w=>w.text)", lang)


@pytest.mark.parametrize("r,en,pt", [
    (row(passed=0), "Cited files unchanged · 0 commit(s) since", "Ficheiros citados sem alterações · 0 commit(s) desde então"),
    (row("changed", 2, 5), "2 cited file(s) changed · 5 commit(s) since", "2 ficheiro(s) citado(s) mudaram · 5 commit(s) desde então"),
    (row("gone"), "Cannot be compared: the commit no longer exists in this repo", "Não comparável: o commit já não existe neste repo"),
    (pending({"state": "waiting", "reason": ""}), "Waiting its turn", "À espera da vez"),
    (pending({"state": "running", "reason": ""}), "Being made…", "A gerar…"),
    (pending({"state": "cancelled", "reason": ""}), "Cancelled", "Cancelada"),
    (pending({"state": "failed", "reason": "because"}), "Failed: because", "Falhou: because"),
    (pending({"state": "interrupted", "reason": "the reason"}), "the reason", "the reason")])
def test_the_words_for_each_state_in_both_languages(r, en, pt):
    assert words(block(r)) == [en] and words(block(r), "pt") == [pt]


def test_a_document_without_linked_imports_warns_and_suggests_another_folder():
    r = row(unlinked=True)
    en = "No import was linked to a file of the project: the dependencies may be missing. Try «Another language or folder»"
    pt = "Nenhum import ficou ligado a um ficheiro do projeto: podem faltar dependências. Experimenta «Outra linguagem ou pasta»"
    assert words(block(r))[1:] == [en] and words(block(r), "pt")[1:] == [pt]
    assert page(f"dgmView({json.dumps(block(r))},tt).rows[0].words[1].cls") == "warn"
    assert en in page(f"pjDiagrams({json.dumps(block(r))})") and len(words(block(row(unlinked=False)))) == 1


def test_a_failed_run_does_not_hide_the_document_before_it():
    r = row(passed=1, run={"state": "failed", "reason": "x"})
    assert words(block(r)) == ["Cited files unchanged · 1 commit(s) since", "Failed: x"]
    v = page(f"dgmView({json.dumps(block(r))},tt).rows[0]")
    assert v["canOpen"] and v["canAgain"] and not v["canCancel"]


def test_the_block_shows_even_without_documents():
    html = page(f"pjDiagrams({json.dumps(block(proposals=[{'lang': 'py', 'folder': '', 'files': 7}]))})")
    assert "Diagrams and analysis" in html and 'data-dgmact="generate"' in html and "disabled" not in html
    assert "Made from the last commit of main; uncommitted changes are left out" in html
    assert "Contains excerpts of the code: do not share it outside the team" in html
    off = page(f"pjDiagrams({json.dumps(block(reason='No reason at all'))})")
    assert "No reason at all" in off
    buttons = re.findall(r"<button[^>]*data-dgmact=\"generate\"[^>]*>", off)
    assert buttons and all("disabled" in x for x in buttons)


def test_no_block_in_the_demo():
    assert call("dgmView(null)") is None and page("pjDiagrams(null)") == ""


def test_only_a_running_row_can_be_cancelled():
    for state in ("waiting", "running"):
        v = page(f"dgmView({json.dumps(block(row(run={'state': state, 'reason': ''})))},tt).rows[0]")
        assert v["canCancel"] and not v["canAgain"] and v["canOpen"]            # the previous version stays readable meanwhile
        assert not page(f"dgmView({json.dumps(block(pending({'state': state})))},tt).rows[0]")["canOpen"]
    v = page(f"dgmView({json.dumps(block(row()))},tt).rows[0]")
    assert v["canOpen"] and v["canAgain"] and not v["canCancel"]
    off = page(f"dgmView({json.dumps(block(row(), reason='x'))},tt).rows[0]")
    assert off["canOpen"] and not off["canAgain"]


def test_a_line_says_what_where_and_how_much():
    html = page(f"pjDiagrams({json.dumps(block(row(folder='app', removed=['conf/.env.py'])))})")
    assert "Code analysis · Python · app" in html and COMMIT[:7] in html and COMMIT not in html and "free" in html and "conf/.env.py" in html
    assert "grátis" in page(f"pjDiagrams({json.dumps(block(row()))})", "pt")


def test_the_documents_block_is_unchanged_and_comes_first():
    assert "pjDocs(d.docs),pjDiagrams(d.diagrams)]" in SRC
    docs = [{"kind": "readme", "path": "README.md", "title": "R", "age_s": 5}]
    html = page(f"pjDocs({json.dumps(docs)})")
    assert 'id="pj-docs"' in html and "Diagrams" not in html


def test_the_iframe_only_allows_scripts():
    opener = cut("async function openDiagram", "\n}\n")
    assert re.findall(r'sandbox[",=]+\s*"?([a-z -]+)', opener) == ["allow-scripts"] and "allow-same-origin" not in SRC
    assert "no-referrer" in opener and '"open"' in opener
    assert 'id="dgmD"' in SRC and "<iframe" not in SRC          # it only exists while a document is open


def test_names_are_escaped():
    evil = '<img src=x onerror="alert(1)">'
    b = block(row(folder=evil, branch=evil, removed=[evil], run={"state": "failed", "reason": evil}), reason=evil, proposals=[{"lang": "py", "folder": evil, "files": 1}])
    b["branch"] = evil
    assert "<img" not in page(f"pjDiagrams({json.dumps(b)})")


def test_what_is_being_typed_survives_the_refresh():
    b = json.dumps(block())
    html = page(f"(PJ.dgm={{lang:'java',folder:'src/main'}},PJ.open.dgm=true,pjDiagrams({b}))")
    assert 'value="src/main"' in html and re.search(r'<option value="java"[^>]*selected', html) and re.search(r'<details[^>]*data-pjopen="dgm" open', html)


def test_every_word_of_the_block_has_a_portuguese_translation():
    body = cut("function dgmView", "// </routes>") + cut("function pjDiagrams", "\nfunction pjTools") + cut("async function openDiagram", "\n}\n") + cut("async function diagramAction", "\n}\n")
    keys = set(re.findall(r'\bt{1,2}\("([^"]+)"', body))
    assert len(keys) > 15
    for text in keys:
        assert f"{json.dumps(text, ensure_ascii=False)}:" in SRC, text
