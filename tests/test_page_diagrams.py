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
                      cut("function ago(iso", "\nconst _PHASES"), "const _fmt=(k)=>k;", cut("function fmtMoney(", "\n"), cut("const agoS=", "\n"), cut("// <routes>", "// </routes>"),
                      "const PJ={open:{},dgm:{}};", cut("function pjBlock(", "\nfunction stageName"), cut("const DOC_GROUPS=", "\nfunction pjTools"),
                      f"console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


CODE = {"en": "Contains excerpts of the code: do not share it outside the team", "pt": "Contém excertos do código: não partilhar fora da equipa"}


def words(b, lang="en"):
    """Without the warning that every analysis with a page carries (see test_only_the_analysis_warns_about_code)."""
    return [x for x in page(f"dgmView({json.dumps(b)},tt).rows[0].words.map(w=>w.text)", lang) if x != CODE[lang]]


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
    assert "no-referrer" in opener and '{action:"open",id}' in SRC
    assert 'id="dgmD"' in SRC and "<iframe" not in SRC          # it only exists while a document is open


def test_names_are_escaped():
    evil = '<img src=x onerror="alert(1)">'
    b = block(row(folder=evil, branch=evil, removed=[evil], run={"state": "failed", "reason": evil}), reason=evil, proposals=[{"lang": "py", "folder": evil, "files": 1}])
    b.update(branch=evil, diagram_reason=evil, diagrams=[making("architecture", evil)], rows=[*b["rows"], diagram("sequence", evil, branch=evil)])
    assert "<img" not in page(f"pjDiagrams({json.dumps(b)})")


# ---------------------------------------------------------------- the diagrams drawn by a worker
def diagram(kind="architecture", subject="", **kw):
    return row(**{"kind": kind, "subject": subject, "lang": "en", "id": "d" * 16, "request": "r-1", "unpriced": False, **kw})


def making(kind="architecture", subject="", status="working", verifying=False):
    return {"request": "r-1", "kind": kind, "subject": subject, "status": status, "verifying": verifying}


def view(b, lang="en"):
    return page(f"dgmView({json.dumps(b)},tt)", lang)


def test_a_diagram_line_never_says_verified():
    for lang, text in (("en", "Cited lines confirmed; the drawing was not checked"), ("pt", "Linhas citadas confirmadas; o desenho não foi conferido")):
        r = view(block(diagram("sequence", "Login")), lang)["rows"][0]
        assert text in [x["text"] for x in r["words"]] and r["title"] == {"en": "Sequence · Login", "pt": "Sequência · Login"}[lang]
        html = page(f"pjDiagrams({json.dumps(block(diagram()))})", lang).lower()
        assert not re.search(r"\bverified\b|\bverificad[oa]\b", html)
    assert view(block(diagram()))["rows"][0]["title"] == "Architecture" and view(block(diagram(subject="Login")), "pt")["rows"][0]["title"] == "Arquitetura · Login"


def disabled(html, act):
    found = re.findall(rf'<button[^>]*data-dgmact="{act}"[^>]*>', html)
    assert found, act
    return ["disabled" in x for x in found]


def test_each_button_follows_its_own_reason():
    b = {**block(row(), diagram(), proposals=[{"lang": "ts", "folder": "", "files": 1}]), "diagram_reason": "no browser"}
    html = page(f"pjDiagrams({json.dumps(b)})")
    assert disabled(html, "generate") == [False, False] and disabled(html, "new") == [True] and disabled(html, "again") == [True] and html.count("no browser") == 1
    b = {**b, "reason": "no language", "diagram_reason": ""}
    html = page(f"pjDiagrams({json.dumps(b)})")
    assert set(disabled(html, "generate")) == {True} and disabled(html, "new") == [False] and disabled(html, "again") == [False] and html.count("no language") == 1
    html = page(f"pjDiagrams({json.dumps({**b, 'reason': 'both', 'diagram_reason': 'both'})})")
    assert html.count("both") == 1 and set(disabled(html, "new") + disabled(html, "generate")) == {True}


def test_a_diagram_being_made_has_a_line_and_its_document_cannot_be_removed():
    for m, en, pt in ((making(), "Being made…", "A gerar…"), (making(verifying=True), "Checking the diagram…", "A verificar o diagrama…"),
                      (making(status="awaiting"), "To decide", "Por decidir"), (making(status="failed"), "Failed", "Falhou")):
        b = {**block(diagram()), "diagrams": [m]}
        for lang, text in (("en", en), ("pt", pt)):
            got = view(b, lang)
            assert got["making"][0]["words"][0]["text"] == text and not got["rows"][0]["canRemove"] and not got["rows"][0]["canAgain"]
    other = view({**block(diagram(subject="X")), "diagrams": [making()]})["rows"][0]
    assert other["canRemove"] and other["canAgain"] and other["canOpen"]
    assert view({**block(diagram(subject="Login")), "diagrams": [making(subject="LOGIN")]})["rows"][0]["canRemove"] is False


def test_every_finished_line_can_be_removed_the_analysis_too():
    for r in (row(), diagram(), pending({"state": "failed", "reason": "x"})):
        assert view(block(r))["rows"][0]["canRemove"] and 'data-dgmact="remove"' in page(f"pjDiagrams({json.dumps(block(r))})")
    assert not view(block(row(run={"state": "running", "reason": ""})))["rows"][0]["canRemove"]
    act = cut("async function diagramAction", "\n}\n")
    assert "armed(b," in act and "Remove it? It cost tokens and cannot be recovered" in act


def test_unpriced_is_not_free():
    cost = lambda **kw: page(f"pjDiagrams({json.dumps(block(diagram(**kw)))})")      # noqa: E731
    assert "$1.25" in cost(cost=1.25) and "free" not in cost(cost=1.25)
    assert "no price" in cost(cost=0, unpriced=True) and "free" not in cost(cost=0, unpriced=True) and "$0.50+" in cost(cost=0.5, unpriced=True)
    assert "free" not in cost(cost=0) and "no price" not in cost(cost=0)                # not measured yet: nothing is said
    assert "sem preço" in page(f"pjDiagrams({json.dumps(block(diagram(unpriced=True)))})", "pt")


def test_only_the_analysis_warns_about_code():
    for lang in ("en", "pt"):
        texts = [[x["text"] for x in r["words"]] for r in view(block(row(), diagram()), lang)["rows"]]
        assert CODE[lang] in texts[0] and CODE[lang] not in texts[1]
    assert CODE["en"] not in page(f"pjDiagrams({json.dumps(block(proposals=[{'lang': 'py', 'folder': '', 'files': 7}]))})")


FORM = cut("const DGM_SRC=", "let dgmSeq") + cut("const SRC_LABEL=", "\n") + "\n" + cut("function phaseModelRows(", "\n}\n") + "\n}\n"


def form(expr, lang="en"):
    global SRC
    keep, marker = SRC, "// </routes>"
    SRC = SRC.replace(marker, FORM + marker, 1)
    try:
        return page(expr, lang)
    finally:
        SRC = keep


def test_the_window_shows_the_model_and_where_it_comes_from():
    def html(model, source, lang):
        return form(f"dgmModelRow({json.dumps([{'phase': 'build', 'label': 'Implementation', 'model': model, 'source': source}])},['opus','qwen'])", lang)
    assert "opus" in html("opus", "config", "en") and "from Settings" in html("opus", "config", "en") and "das Definições" in html("opus", "config", "pt")
    note = lambda *a: html(*a).split("</label>")[1]      # noqa: E731 - said in full under the menu too: on a phone the menu cuts it
    assert "Default model: opus, from Settings" in note("opus", "config", "en") and "Modelo por omissão: Claude Code, do Claude Code" in note("", "claude", "pt")
    assert "do Claude Code" in html("", "claude", "pt") and "from Claude Code" in html("", "claude", "en")
    assert "Implementation" not in html("opus", "config", "en") and 'data-phase="build"' in html("opus", "config", "en")


def test_only_a_changed_model_is_sent():
    assert page("dgmAsk('sequence','  Login ','')") == {"action": "request", "type": "sequence", "subject": "Login"}
    assert page("dgmAsk('architecture','','opus')") == {"action": "request", "type": "architecture", "subject": "", "phase_models": {"build": "opus"}}


def test_the_window_asks_for_a_subject_only_for_a_sequence():
    dialog = cut('<dialog id="dgmNewD"', "</dialog>")
    assert 'maxlength="120"' in dialog and 'value="architecture"' in dialog and 'value="sequence"' in dialog and 'id="dgmModel"' in dialog
    assert '.required=$("dgmKind").value==="sequence"' in SRC


def test_a_subject_with_markup_is_only_text():
    evil = "<script>alert(1)</script> \"'"
    b = {**block(diagram(subject=evil)), "diagrams": [making("sequence", evil)]}
    html = page(f"pjDiagrams({json.dumps(b)})")
    assert "<script" not in html and "&lt;script&gt;" in html and "✨" in page(f"pjDiagrams({json.dumps(block(diagram(subject='✨')))})")
    assert '$("dgmTitle").textContent=title' in SRC and '["title",title]' in SRC


def test_what_is_being_typed_survives_the_refresh():
    b = json.dumps(block())
    html = page(f"(PJ.dgm={{lang:'java',folder:'src/main'}},PJ.open.dgm=true,pjDiagrams({b}))")
    assert 'value="src/main"' in html and re.search(r'<option value="java"[^>]*selected', html) and re.search(r'<details[^>]*data-pjopen="dgm" open', html)


def test_every_word_of_the_block_has_a_portuguese_translation():
    body = cut("function dgmView", "// </routes>") + cut("function pjDiagrams", "\nfunction pjTools") + cut("async function openDiagram", "\n}\n") + cut("async function diagramAction", "\n}\n") + cut("async function openDiagramForm", "\n}\n")
    keys = set(re.findall(r'\bt{1,2}\("([^"]+)"', body))
    assert len(keys) > 15
    for text in keys:
        assert f"{json.dumps(text, ensure_ascii=False)}:" in SRC, text
