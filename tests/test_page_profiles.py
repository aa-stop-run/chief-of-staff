"""«Model profiles» in Settings, the page's side: the draft, the sentences and the HTML (the `// <profiles>` region of index.html, run with node)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = (Path(__file__).resolve().parent.parent / "app" / "index.html").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(code: str):
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def call(expr: str, lang: str = "en", **data):
    """`expr` with `data` as variables; `tt` translates like the page's own and fails on a text without a Portuguese version."""
    pt = re.search(r"const PT = (\{.*?\n\});\nlet LANG", SRC, re.S).group(1)
    return run(f"const PT={pt};\nconst LANG_={json.dumps(lang)};\n"
               "const tt=(s,v)=>{if(!(s in PT))throw new Error('untranslated: '+s);const t=LANG_==='pt'?PT[s]:s;"
               "return v?t.replace(/\\{(\\w+)\\}/g,(m,k)=>k in v?v[k]:m):t;};\n"
               + next(line for line in SRC.splitlines() if line.startswith("const esc=")) + "\n"
               + SRC[SRC.index("// <profiles>"):SRC.index("// </profiles>")]
               + "".join(f"\nconst {k}={json.dumps(v)};" for k, v in data.items()) + f"\nconsole.log(JSON.stringify({expr}))")


def row(name, kind="manual", **kw):
    return {"name": name, "kind": kind, "generated": kind == "generated", "state": "none", "problems": [], "real": False, "settings": "/s/" + name, "health": "", "fallback": "",
            "max_running": None, "local": False, "prices": None, **kw}


GEN = row("gen", "generated", state="up", health="http://pc:4000/v1/models", fallback="qwen", max_running=2, prices={"input": 1, "output": 2.5},
          api={"base_url": "http://pc:4000", "model": "m", "small_model": "s", "context": 131072, "key_command": "cat ~/key"})
QWEN = row("qwen", state="down", health="http://pc/", local=True)
VIEW = {"profiles": [GEN, QWEN], "broken": False, "menu": ["opus", "sonnet"], "anthropic_fallback": True, "home_dir": "/h/profiles"}
UI = "{open:null,draft:null,ask:null,result:null}"


def body(steps, start="pfNew(g)", ask="null", **data):
    """The request after typing `steps` [[field, value]…] in the form."""
    return call(f"pfBody(steps.reduce((d,[k,x])=>pfSet(d,k,x),{start}),{ask})", steps=steps, g=data.get("g"))


# ---------------------------------------------------------------- the draft and what is sent
def test_a_new_profile_is_sent_whole():
    assert body([["name", " new "], ["base_url", "http://pc:4000/"], ["model", "m"], ["context", "131072"]]) == {
        "name": "new", "create": True, "changes": {"base_url": "http://pc:4000/", "model": "m", "context": 131072, "health": "http://pc:4000/v1/models"}}
    full = body([["name", "n"], ["base_url", "http://a"], ["model", "m"], ["small_model", "s"], ["context", "x1"], ["key_command", "cat k"], ["health", ""], ["fallback", "qwen"],
                 ["max_running", "2"], ["cost", "prices"], ["input", "0,5"], ["output", "2"]], ask='{expect:"abc"}')
    assert full["expect"] == "abc" and full["changes"] == {"base_url": "http://a", "model": "m", "small_model": "s", "context": "x1", "key_command": "cat k", "health": None,
                                                           "fallback": "qwen", "max_running": 2, "prices": {"input": 0.5, "output": 2}}


@pytest.mark.parametrize("steps,changes", [
    ([], {}), ([["model", "other"]], {"model": "other"}), ([["model", "other"], ["model", "m"]], {}), ([["small_model", ""]], {"small_model": None}),
    ([["max_running", ""]], {"max_running": None}), ([["fallback", ""]], {"fallback": ""}), ([["key_command", ""]], {"key_command": None}),
    ([["cost", "local"]], {"local": True}), ([["cost", "none"]], {"local": None, "prices": None}), ([["output", "3"]], {"prices": {"input": 1, "output": 3}}),
    ([["base_url", "http://b"]], {"base_url": "http://b", "health": "http://b/v1/models"})])
def test_an_edit_sends_only_the_differences(steps, changes):
    assert body(steps, g=GEN) == {"name": "gen", "create": False, "changes": changes}


def test_the_health_address_follows_the_api_until_it_is_written():
    got = call("""(()=>{const a=pfSet(pfNew(null),"base_url","http://a/"),b=pfSet(a,"base_url","http://b"),c=pfSet(pfSet(b,"health","http://h"),"base_url","http://c");
      return [a.now.health,b.now.health,c.now.health,pfNew(null).now.health,pfHealthDefault("")]})()""")
    assert got == ["http://a/v1/models", "http://b/v1/models", "http://h", "", ""]


def test_the_draft_is_never_changed_in_place():
    assert call('(()=>{const a=pfNew(g),t=JSON.stringify(a);pfSet(a,"model","x");return JSON.stringify(a)===t})()', g=GEN) is True


def test_a_hidden_value_is_not_sent_back():
    hidden = {**QWEN, "health": "http://pc/?key=«hidden»"}
    assert body([["max_running", "1"]], g=hidden)["changes"] == {"max_running": 1}


# ---------------------------------------------------------------- the sentences
HEALTH = [("ok", 200, "answers"), ("auth", 401, "asks for a key"), ("missing", 404, "check the address"), ("down", None, "off"), ("other", 302, "302")]


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_health_sentences(lang):
    got = [call("pfHealthText(h,tt)", lang, h={"state": s, "code": c}) for s, c, _ in HEALTH]
    assert len(set(got)) == 5
    for text, (_, _, words) in zip(got, HEALTH):
        assert ("does not prove" if lang == "en" else "não prova") in text and (lang == "pt" or words in text)
    assert "prove" not in call("pfHealthText(h,tt)", h={"state": "none", "code": None})


def test_the_confirmation_shows_the_whole_command_and_who_is_affected():
    c = {"expect": "e", "reasons": [{"code": "command", "url": "http://pc", "command": "cat '<b>'"}, {"code": "live", "workers": [{"name": "w<1>", "id": "a1", "state": "idle"}]},
                                    {"code": "live_unknown"}, {"code": "queue", "requests": [{"id": "r", "title": "T <i>"}]}]}
    for lang in ("en", "pt"):
        h = call("pfConfirm(c,tt)", lang, c=c)
        assert "cat &#39;&lt;b&gt;&#39;" in h and "http://pc" in h and "w&lt;1&gt;" in h and "T &lt;i&gt;" in h and "<b>'" not in h


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_every_notice_and_use_has_words(lang):
    notices = call("pfNotices(n,tt)", lang, n=["context_small", "health_kept", "old_costs", "settings_missing", "no_price"])
    assert len(set(notices)) == 5 and all(notices)
    uses = {"phases": ["feature:build"], "fallbacks": ["b"], "pipelines": ["My <flow>"], "requests": [{"id": "r", "title": "T"}], "workers": [{"name": "w", "id": "a1b2c3", "state": "blocked"}]}
    h = call("pfUses(u,tt)", lang, u=uses)
    assert all(x in h for x in ("feature:build", "My &lt;flow&gt;", ">T<", 'data-cp="claude stop a1b2c3"', "blocked"))


# ---------------------------------------------------------------- the section
def html(view=None, ui=UI, lang="en"):
    return call(f"pfHtml(v,{ui},tt)", lang, v=view or VIEW)


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_the_form_says_what_the_user_must_know(lang):
    new = html(ui='{open:"",draft:pfNew(null),ask:null,result:null}', lang=lang)
    for words in (("never the key", "gateway", "next start", "wait", "no price") if lang == "en" else ("nunca a chave", "gateway", "próximo arranque", "sem preço")):
        assert words in new or words == "wait", words
    assert "2027" not in new
    off = html({**VIEW, "anthropic_fallback": False}, '{open:"",draft:pfNew(null),ask:null,result:null}', lang)
    assert ("means waiting" if lang == "en" else "significa esperar") in off and ("means waiting" if lang == "en" else "significa esperar") not in new
    assert new.count("<label") >= 9 and 'data-pf="name"' in new and 'data-pf="settings"' not in new


def test_a_manual_profile_offers_its_path_and_not_the_api():
    h = html(ui='{open:"qwen",draft:pfNew(v.profiles[1]),ask:null,result:null}')
    assert 'data-pf="settings"' in h and 'data-pf="base_url"' not in h and 'data-pf="key_command"' not in h and 'data-pf="name"' not in h
    assert "never opens" in h and 'data-pf="input"' not in h                      # it is local: no prices are asked


def test_the_fallback_menu_leaves_itself_out_and_keeps_what_is_stored():
    odd = {**GEN, "fallback": "gone"}
    h = html({**VIEW, "profiles": [odd, QWEN, row("bad", "ignored")]}, '{open:"gen",draft:pfNew(v.profiles[0]),ask:null,result:null}')
    menu = re.search(r'<select data-pf="fallback".*?</select>', h, re.S)[0]
    assert re.findall(r'value="([^"]*)"', menu) == ["", "qwen", "opus", "sonnet", "gone"] and '"gone" selected' in menu


def test_save_waits_for_a_change_and_asks_twice():
    save = r'data-pfb="save"[^>]*>([^<]*)<'
    same = re.search(save, html(ui='{open:"gen",draft:pfNew(v.profiles[0]),ask:null,result:null}'))
    asked = html(ui='{open:"gen",draft:pfSet(pfNew(v.profiles[0]),"model","x"),ask:{expect:"e",reasons:[{code:"live_unknown"}]},result:null}')
    assert "disabled" in same[0] and re.search(save, asked)[1] == "Confirm and save" and 'role="alert"' in asked and "disabled" not in re.search(save, asked)[0]


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_the_list_escapes_what_was_written_by_hand(lang):
    bad = row('<script>x</script>"', "ignored", problems=["<img src=x>"], settings="<u>", state="none")
    h = html({**VIEW, "profiles": [GEN, QWEN, bad, row("k", state="unknown")]}, '{open:null,draft:null,ask:null,result:{name:"gen",saved:{health:{state:"missing",code:404},notices:["no_price"]}}}', lang)
    assert "<script>" not in h and "<img" not in h and "<u>" not in h and "404" in h and h.count('data-pfb="remove"') == 4
    assert html({**VIEW, "profiles": [], "broken": True}, lang=lang) != html({**VIEW, "profiles": []}, lang=lang)


def test_a_removal_that_left_the_file_names_it():
    h = html(ui='{open:null,draft:null,ask:null,result:{name:"x",removed:{file_left:"/h/profiles/x.settings.json"}}}')
    assert "/h/profiles/x.settings.json" in h
    assert "claude stop a1" in html(ui='{open:null,draft:null,ask:null,result:{name:"gen",uses:{workers:[{name:"w",id:"a1",state:"idle"}]}}}')


# ---------------------------------------------------------------- the page around it
def func(name):
    return re.search(rf"^(?:async )?function {name}\(.*?^\}}", SRC, re.S | re.M)[0]


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_settings_are_asked_in_the_page_language(lang):
    got = run(f"""let SET=null,asked=[];const LANG={json.dumps(lang)},T="tok",MD={{draft:1}},mdPrune=d=>d,tt=s=>s,toast=(m)=>{{throw new Error(m)}};
      const renderSettings=()=>{{}},PF={{open:null,draft:null,ask:null,result:null}};
      const fetch=async(u,o)=>{{asked.push([u,o.headers]);return {{ok:true,json:async()=>({{models:{{}},profiles:{{profiles:[]}}}})}}}};
      {func("loadSettings")}
      loadSettings().then(()=>console.log(JSON.stringify(asked)));""")
    assert got == [["/api/settings", {"X-Lang": lang, "X-Token": "tok"}]]


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_the_state_is_asked_in_the_page_language(lang):
    got = run(f"""let S=null,FH="",UI_V="",asked=[];const LANG={json.dumps(lang)},T="tok",ROUTE={{view:"today"}},render=()=>{{}},document={{}};
      const fetch=async(u,o)=>{{asked.push([u,o.headers]);return {{ok:true,status:200,json:async()=>({{features:[],ui:"1"}})}}}};
      {func("load")}
      load().then(()=>console.log(JSON.stringify(asked)));""")
    assert got == [["/api/state", {"X-Token": "tok", "X-Lang": lang}]]


def test_the_draft_is_outside_what_settings_draws_again():
    assert "PF" not in func("renderSettings") and "renderProfiles()" in func("renderSettings") and 'id="setProfiles"' in func("renderSettings")
    assert re.search(r"^const PF=\{", SRC, re.M)


def test_after_a_save_the_menus_are_asked_again():
    after = func("pfDone")
    assert 'nfModelsKey=""' in after and "pmRefresh()" in after and "loadSettings()" in after and "load()" in after
    assert "armed(" in func("pfRemove")
