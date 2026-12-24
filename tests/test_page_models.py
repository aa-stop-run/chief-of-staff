"""«Models» in Settings, the page's side: the draft, the sentences and the HTML (the `// <models>` region of index.html, run with node)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = (Path(__file__).resolve().parent.parent / "app" / "index.html").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def region() -> str:
    return SRC[SRC.index("// <models>"):SRC.index("// </models>")]


def call(expr: str, lang: str = "en", **data):
    """`expr` with `data` as variables; `tt` translates like the page's own and fails on a text without a Portuguese version."""
    pt = re.search(r"const PT = (\{.*?\n\});\nlet LANG", SRC, re.S).group(1)
    code = (f"const PT={pt};\nconst LANG_={json.dumps(lang)};\n"
            "const tt=(s,v)=>{if(!(s in PT))throw new Error('untranslated: '+s);const t=LANG_==='pt'?PT[s]:s;"
            "return v?t.replace(/\\{(\\w+)\\}/g,(m,k)=>k in v?v[k]:m):t;};\n"
            + next(line for line in SRC.splitlines() if line.startswith("const esc=")) + "\n" + region()
            + "".join(f"\nconst {k}={json.dumps(v)};" for k, v in data.items()) + f"\nconsole.log(JSON.stringify({expr}))")
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def row(phase, model="", state="default", effort="", estate="default", warn=None):
    return {"phase": phase, "model": model, "model_state": state, "effort": effort, "effort_state": estate, "warn": warn}


VIEW = {"rows": [row("build", "qwen", "menu", "low", "ok"), row("review"), row("qa", "", "follow"), row("sanitize")],
        "exceptions": [{"key": "feature:build", "kind": "feature", "phase": "build", "model": "opus", "model_state": "menu", "warn": None}],
        "dead": [{"map": "phase_models", "key": "bild", "value": "opus"}],
        "models": ["opus", "sonnet"], "profiles": ["qwen"], "efforts": ["low", "high"],
        "pairs": [["feature", "build"], ["feature", "review"], ["fix", "build"]], "anthropic_fallback": True}
HTML = "mdHtml(v,d,{open:true,add:{},ask:null},tt,{phase:p=>p,kind:k=>k})"


# ---------------------------------------------------------------- the draft
def test_the_draft_keeps_only_differences_and_never_changes_the_old_one():
    got = call("""(()=>{const a=mdNew(),b=mdSet(a,v,"pm","review","opus"),c=mdSet(b,v,"pe","build",null),e=mdSet(c,v,"fb","",false);
      const back=mdSet(mdSet(mdSet(e,v,"pm","review",null),v,"pe","build","low"),v,"fb","",true);
      return [mdCount(a),mdCount(e),mdBody(e,""),mdCount(back),mdSet(a,v,"pm","qa",""),mdSet(a,v,"pm","build","qwen")]})()""", v=VIEW)
    assert got == [0, 3, {"phase_models": {"review": "opus"}, "phase_efforts": {"build": None}, "anthropic_fallback": False}, 0,
                   {"pm": {}, "pe": {}, "fb": None}, {"pm": {}, "pe": {}, "fb": None}]


def test_the_body_carries_what_was_confirmed():
    assert call('mdBody(mdSet(mdNew(),v,"pm","build",null),"abc")', v=VIEW) == {"phase_models": {"build": None}, "expect": "abc"}


def test_the_draft_survives_a_reload():
    """Another action in Settings loads everything again: what is not saved stays, what became the saved value stops counting."""
    new = {**VIEW, "rows": [row("build", "qwen", "menu", "low", "ok"), row("review", "opus", "menu"), row("qa", "", "follow")], "dead": []}
    got = call("""(()=>{let d=mdSet(mdSet(mdSet(mdNew(),v,"pm","review","opus"),v,"pm","fix:build","sonnet"),v,"pm","bild",null);
      return [mdCount(d),mdPrune(d,v),mdPrune(d,w)]})()""", v=VIEW, w=new)
    assert got[0] == 3 and got[1]["pm"] == {"review": "opus", "fix:build": "sonnet", "bild": None}
    assert got[2] == {"pm": {"fix:build": "sonnet"}, "pe": {}, "fb": None}


def test_the_draft_lives_outside_what_settings_draws_again():
    draw = SRC[SRC.index("function renderSettings("):SRC.index("function planSet(")]
    assert "renderModels()" in draw and "MD.draft" not in draw
    load = SRC[SRC.index("async function loadSettings("):SRC.index("function renderSettings(")]
    assert "MD.draft=mdPrune(MD.draft,SET.models)" in load
    assert 'if(b.dataset.mdb==="discard"){MD.draft=mdNew()' in SRC


def test_rows_and_exceptions_show_the_draft_over_what_is_saved():
    got = call("""(()=>{let d=mdSet(mdNew(),v,"pm","build","opus");d=mdSet(d,v,"pm","feature:build",null);d=mdSet(d,v,"pm","fix:build","");
      return [mdRows(v,d).map(r=>[r.phase,r.now,r.nowEffort,r.changed]),mdExceptions(v,d).map(x=>[x.key,x.now,x.state])]})()""", v=VIEW)
    assert got == [[["build", "opus", "low", True], ["review", None, None, False], ["qa", "", None, False], ["sanitize", None, None, False]],
                   [["feature:build", "opus", "removed"], ["fix:build", "", "new"]]]


# ---------------------------------------------------------------- the sentences
OFF, TWO = ["qwen"], ["qwen", "qwen-laptop"]


def warn(state, down=(), unknown="", to="", effect=""):
    return {"state": state, "down": list(down), "unknown": unknown, "to": to, "effect": effect}


@pytest.mark.parametrize("w,en,pt", [
    (None, "", ""),
    (warn("moved", OFF, to="qwen-laptop"), "qwen is off: it runs on qwen-laptop", "qwen desligado: corre em qwen-laptop"),
    (warn("unknown", (), "qwen"), "qwen: not checked yet", "qwen: a verificar"),
    (warn("unknown", OFF, "qwen-laptop"), "qwen is off; qwen-laptop: not checked yet", "qwen desligado; qwen-laptop: a verificar"),
    (warn("down", TWO, to="sonnet", effect="runs"), "qwen, qwen-laptop are off: it runs on sonnet", "qwen, qwen-laptop desligados: corre em sonnet"),
    (warn("down", OFF, effect="runs"), "qwen is off: it runs on the request's model, else Claude Code's",
     "qwen desligado: corre no modelo do pedido, senão no do Claude Code"),
    (warn("down", OFF, effect="wait"), "qwen is off: these phases wait until a server answers",
     "qwen desligado: estas fases ficam à espera até um servidor responder"),
    (warn("down", OFF, effect="skip"), "qwen is off: the validation does not run; the card waits for you without it",
     "qwen desligado: a validação não corre; o cartão espera por ti sem ela"),
    (warn("down", OFF, effect="refuse"), "qwen is off: questions are refused until a server answers",
     "qwen desligado: as perguntas são recusadas até um servidor responder"),
])
def test_the_warning_sentences(w, en, pt):
    assert call("mdWarn(w,tt)", w=w) == en and call("mdWarn(w,tt)", "pt", w=w) == pt


def test_what_default_means_on_each_line():
    assert call('["build","qa","sanitize"].map(p=>mdDefault(p,"model",tt))') == [
        "the request's model, else Claude Code's", "the request's model, else sonnet", "Claude Code's"]
    assert call('["build","qa","sanitize"].map(p=>mdDefault(p,"effort",tt))') == ["the pipeline's, else Claude Code's", "Claude Code's", "Claude Code's"]


def test_every_line_says_what_it_covers():
    phases = ["concept", "concept-validation", "spec", "plan", "plan-validation", "build", "review", "qa", "sanitize"]
    assert all(call("p.map(x=>mdCovers(x,tt))", p=phases)) and all(call("p.map(x=>mdCovers(x,tt))", "pt", p=phases))


def test_the_confirmation_names_the_destination():
    c = {"n": 4, "fallback": True, "expect": "x", "to": [
        {"model": "opus", "n": 1, "anthropic": True, "wait": False, "unknown": False}, {"model": "", "n": 1, "anthropic": True, "wait": False, "unknown": False},
        {"model": "qwen", "n": 1, "anthropic": False, "wait": False, "unknown": True}, {"model": "", "n": 1, "anthropic": False, "wait": True, "unknown": False}]}
    text = call("mdConfirm(c,tt)", "pt", c=c)
    assert "1 fase(s) em espera passam a correr em opus, na Anthropic" in text and "modelo do Claude Code" in text
    assert "1 fase(s) em espera podem mudar de modelo; qwen: a verificar" in text and "podem arrancar na Anthropic" in text
    c = {**c, "fallback": False, "to": [c["to"][2], {**c["to"][0], "model": "always", "anthropic": False}]}
    assert "Anthropic" not in call("mdConfirm(c,tt)", c=c) and "always" in call("mdConfirm(c,tt)", c=c)


def test_the_fixed_texts_are_there():
    en, pt = call("mdFixed(tt)"), call("mdFixed(tt)", "pt")
    assert "card" in en["model"] and "pipeline" in en["model"] and "win" in en["model"] and "these settings win" in en["effort"]
    assert "cartão" in pt["model"] and "ganha" in pt["model"] and "estas definições ganham" in pt["effort"]
    assert len(en["off"]) == len(pt["off"]) == 3
    for words, texts in ((("wait", "validation", "refused"), en["off"]), (("espera", "validaç", "recusad"), pt["off"])):
        assert all(w in t for w, t in zip(words, texts))
    for t, f in ((en, "en"), (pt, "pt")):
        html = call(HTML.replace("d,", "mdNew(),", 1), f, v=VIEW)
        assert all(x in html for x in (t["model"], t["effort"], t["hand"], t["when"], *t["off"]))


def test_every_text_has_portuguese():
    """`tt` in `call` throws on a missing one; here every literal of the region is looked up, those with a leading placeholder too."""
    used = set(re.findall(r'\btt\("((?:[^"\\]|\\.)*)"', region()))
    assert len(used) > 30 and not call("u.filter(k=>!(k in PT)||PT[k]===k&&!/^(Claude)/.test(k))", u=sorted(used))


# ---------------------------------------------------------------- the HTML
def test_menus_offer_what_each_line_may_have():
    html = call(HTML.replace("d,", "mdNew(),", 1), v=VIEW)
    menus = {m[0]: re.findall(r'<option value="([^"]*)"( selected)?', m[1]) for m in re.findall(r'<select data-md="pm" data-key="([^"]+)".*?>(.*?)</select>', html)}
    assert [v for v, _ in menus["build"]] == ["d", "=opus", "=sonnet", "=qwen"] and ("=qwen", " selected") in menus["build"]
    assert [v for v, _ in menus["qa"]][:2] == ["d", "="] and ("=", " selected") in menus["qa"]
    assert [v for v, _ in menus["sanitize"]] == ["d", "=opus", "=sonnet"]                       # no profiles there
    assert [v for v, _ in menus["feature:build"]] == ["=", "=opus", "=sonnet", "=qwen"]        # no default: «Remove» is that
    assert html.count("aria-label=") >= html.count("<select") > 0


def test_values_from_the_file_are_escaped_and_marked():
    bad = '"><img src=x onerror=alert(1)>'
    v = {**VIEW, "rows": [row("build", bad, "invalid", bad, "invalid", warn("moved", [bad], to=bad)), row("plan", "old", "offmenu"), row("sanitize", "qwen", "noprofile")],
         "dead": [{"map": "phase_models", "key": bad, "value": bad}], "models": [bad], "profiles": [bad]}
    html = call(HTML.replace("d,", "mdNew(),", 1), v=v)
    assert "<img" not in html and "&lt;img" in html
    assert "invalid: ignored" in html and "not in the menu: it still applies" in html and "it does not work here: choose a model of the menu" in html


def test_a_warning_belongs_to_the_saved_value():
    v = {**VIEW, "rows": [row("build", "qwen", "menu", warn=warn("down", OFF, effect="wait"))]}
    assert "mdwarn" in call(HTML.replace("d,", "mdNew(),", 1), v=v)
    assert "mdwarn" not in call(HTML.replace("d,", 'mdSet(mdNew(),v,"pm","build","opus"),', 1), v=v)


def test_the_save_button_counts_and_turns_into_a_confirmation():
    none = call(HTML.replace("d,", "mdNew(),", 1), v=VIEW)
    assert re.search(r'data-mdb="save"[^>]*disabled', none) and 'data-mdb="discard"' not in none
    one = HTML.replace("d,", 'mdSet(mdNew(),v,"pm","review","opus"),', 1)
    html = call(one, v=VIEW)
    assert "Save (1)" in html and 'data-mdb="discard"' in html and "Confirm and save" not in html
    ask = {"n": 1, "fallback": True, "expect": "x", "to": [{"model": "opus", "n": 1, "anthropic": True, "wait": False, "unknown": False}]}
    html = call(one.replace("ask:null", "ask"), v=VIEW, ask=ask)
    assert "Confirm and save" in html and "opus" in html


def test_a_new_exception_offers_only_what_is_free():
    assert call('[mdFree(v,mdNew(),"feature"),mdFree(v,mdNew(),"fix"),mdFree(v,mdSet(mdNew(),v,"pm","fix:build","opus"),"fix"),'
                'mdFree(v,mdSet(mdNew(),v,"pm","feature:build",null),"feature")]', v=VIEW) == [["review"], ["build"], [], ["build", "review"]]


# ---------------------------------------------------------------- the rest of the page after a save
def test_card_choice_is_kept():
    old = {"data": {"phases": [1]}, "sel": {"build": "opus"}}
    new = {"phases": [2], "chosen": {"build": "haiku"}}
    assert call("pmMerge(o,n)", o=old, n=new) == {"data": new, "sel": {"build": "opus"}}
    assert call("pmMerge({},n)", n=new) == {"data": new, "sel": {"build": "haiku"}}          # nothing on screen yet: what is saved


def test_a_save_refreshes_the_new_request_dialog_and_the_open_cards():
    js = SRC[SRC.index("async function mdSave("):]
    js = js[:js.index("\n}\n")]
    assert 'nfModelsKey=""' in js and "pmRefresh()" in js and "loadSettings()" in js
