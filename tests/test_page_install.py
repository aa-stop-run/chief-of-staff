"""«Install on this server» on a project page and on an integrated card: the pure helpers that decide what is offered."""
import json
import re
import subprocess

import pytest

from test_i18n import _pt_dict
from test_page_projects import HTML, call, pytestmark  # noqa: F401  (same node runner; skipped without node)

SRC = HTML.read_text(encoding="utf-8")


def view(ins, plan=None):
    return call(f"installView({json.dumps(ins)},{json.dumps(plan)})")


def ins(method="compose", busy=None):
    return {"method": method, "command": "", "error": "", "busy": busy, "last": None}


def test_not_a_git_project_means_no_block():
    assert view(None) is None


@pytest.mark.parametrize("method,word", [("compose", "docker compose up -d --build"), ("command", "install command"), ("", "only updates the code")])
def test_the_block_says_how_the_project_is_installed(method, word):
    assert word in view(ins(method))["how"]


def test_first_the_plan_then_the_confirmation():
    v = view(ins())
    assert v["canPlan"] and not v["canGo"]
    v = view(ins(), {"ok": True, "expect": {}})
    assert not v["canPlan"] and v["canGo"]


def test_a_plan_with_problems_cannot_be_confirmed():
    v = view(ins(), {"ok": False, "problems": ["diverged"]})
    assert not v["canGo"] and not v["canPlan"]


def test_nothing_is_offered_while_installing():
    v = view(ins(busy="compose"), {"ok": True})
    assert v["busy"] == "compose" and not v["canPlan"] and not v["canGo"]


def test_the_page_sends_the_confirmed_plan_and_never_a_command():
    body = SRC[SRC.index("async function installAction"):SRC.index("async function dockerAction")]
    assert "expect:PJ.install.expect" in body and "command" not in body.replace("confirm", "")


# ---- what came out of the verification ----
def _fn(name):
    """A top-level function of the page, as written."""
    a = SRC.index(f"function {name}(")
    return SRC[a:SRC.index("\n}\n", a) + 2]


def _line(start):
    a = SRC.index(start)
    return SRC[a:SRC.index("\n", a)]


def page(expr, lang="en"):
    """Run `expr` with the page's own functions that build the install block and the card, in one language."""
    routes, review = (SRC[SRC.index(f"// <{r}>"):SRC.index(f"// </{r}>")] for r in ("routes", "review"))
    code = "\n".join([routes, review, f"const PT={json.dumps(_pt_dict())};let LANG={json.dumps(lang)};var PJ={{install:null,verify:null}};var UI={{}};const fui=id=>UI;",
                      *(_line(x) for x in ("const up1=", "const _fmt=", "const tt=", "const esc=", "const cp=", "const agoS=")), SRC[SRC.index("function ago("):SRC.index("const _PHASES=")],
                      "const pjBlock=(id,title,body)=>body;",
                      *(_fn(n) for n in ("verifyFailHtml", "installNoticeHtml", "installPlanHtml", "verifyPlanHtml", "pjInstall", "landInstallHtml")),
                      f"console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


BACK = {"commit": "a1b2c3d4e5f6", "state": "verified", "at": 1.0, "undone": 2, "computed": 2.0,
        "step1": ["cd /srv/alfa", "git switch --detach a1b2c3d4e5f6", "bash -c 'a && b'"], "step2": ["git switch main"]}


def last(state="verify-failed", **kw):
    return {"method": "compose", "state": state, "ok": state in ("verified", "unverified"), "steps": [], "output": "out", "started": 1.0, "at": 2.0,
            "commit": "c" * 40, "branch": "main", "dirty": False, "moved": state == "moved", "once": False, "cut": 0, "back": None, **kw}


def block(state="verify-failed", can_verify=False, busy=None, **kw):
    return {**ins(busy=busy), "phase": "", "verify": "curl x", "verify_timeout": 120, "history": "", "can_verify": can_verify, "last": last(state, **kw)}


def project(b, lang="en", plan=None, vplan=None):
    return page(f"(PJ.install={json.dumps(plan)},PJ.verify={json.dumps(vplan)},pjInstall({json.dumps(b)}))", lang)


def card(b, lang="en", land_state="", **ui):
    f = {"id": "a", "landing": "install", "install": b, **({"land_state": land_state} if land_state else {})}
    return page(f"(UI={json.dumps(ui)},landInstallHtml({json.dumps(f)},'a','<i>skip</i>',''))", lang)


def outside_details(html):
    return re.sub(r"<details.*?</details>", "", html, flags=re.S)


STATES = {"verified": ("installed, verified", "instalado, verificado"), "unverified": ("installed, not verified", "instalado, não verificado"),
          "verify-failed": ("Verification failed", "Verificação falhada"),
          "unfinished": ("installed, verification not finished", "instalado, verificação por concluir"),
          "unknown": ("result unknown (the install may still be running)", "resultado desconhecido (o install pode ainda estar a correr)"),
          "moved": ("the code changed during the install: install again", "o código mudou durante a instalação: instala de novo"),
          "failed": ("failed", "falhou")}


@pytest.mark.parametrize("state", STATES)
def test_every_state_has_words_in_both_languages(state):
    en, pt = STATES[state]
    assert page(f"installWords({json.dumps(last(state))})") == en
    assert en in project(block(state)) and pt in project(block(state), "pt")


def test_the_history_events_are_translated():
    pt = _pt_dict()
    assert pt["installed, verified"] == "instalado, verificado" and pt["installed, not verified"] == "instalado, não verificado"
    assert pt["finished with the verification failed"] == "terminado com a verificação falhada"
    assert pt["finished without completing the verification"] == "terminado sem concluir a verificação"


def test_while_it_runs_the_page_says_which_part():
    assert view({**ins(busy="compose"), "phase": "installing"})["busyText"] == "Installing…"
    assert view({**ins(busy="compose"), "phase": "verifying"})["busyText"] == "Verifying…"
    b = {**block(busy="compose"), "phase": "verifying"}
    for html in (project(b, "pt"), card(b, "pt", "verify-failed")):
        assert "A verificar…" in html and "git switch" not in outside_details(html)          # nothing of the last result meanwhile


@pytest.mark.parametrize("show", [project, lambda b, lang="en": card(b, lang, "verify-failed")])
def test_the_failure_notice_has_everything(show):
    b = block(output="<script>boom</script>", back=BACK, once=True, cut=10, dirty=True)
    html = outside_details(show(b))
    assert "&lt;script&gt;boom" in html and "<script>" not in html
    for text in ("it answered once, but time ran out before the second confirmation", "attempt stopped after 10 s", "a1b2c3d4e5f6", "verified",
                 "This undoes 2 commit(s)", "uncommitted changes", "Data and migrations", "detached HEAD"):
        assert text.lower() in html.lower(), text
    copies = re.findall(r'data-cp="([^"]*)"', html)
    assert copies[-4:] == ["cd /srv/alfa", "git switch --detach a1b2c3d4e5f6", "bash -c &#39;a &amp;&amp; b&#39;", "git switch main"]
    assert html.count("<code>cd /srv/alfa</code>") == 1
    pt = outside_details(show(b, "pt"))
    for text in ("respondeu bem uma vez, mas o tempo acabou antes da segunda confirmação", "tentativa cortada aos 10 s", "Os dados e as migrações"):
        assert text.lower() in pt.lower(), text


def test_nothing_in_the_notice_runs_a_command():
    body = _fn("verifyFailHtml")
    assert "data-act" not in body and "data-insact" not in body and "api(" not in body
    html = page(f"verifyFailHtml({json.dumps(last(back=BACK))})")
    assert set(re.findall(r"data-[a-z]+", html)) == {"data-cp"}


def test_without_an_earlier_commit_it_says_so():
    html = outside_details(project(block(output="")))
    assert "No earlier commit is known" in html and "data-cp" not in html.replace(BACK["commit"], "") and "<pre" not in html
    assert "Não há commit anterior conhecido" in project(block(), "pt")
    for undone in (0, None):
        assert "This undoes" not in project(block(back={**BACK, "undone": undone}))


@pytest.mark.parametrize("lang,words", [("en", "The code changed during the install: install again"), ("pt", "O código mudou durante a instalação: instala de novo")])
def test_a_moved_head_asks_for_a_new_install(lang, words):
    for state in ("unverified", "moved"):
        b = block(state, moved=True)
        for html in (outside_details(project(b, lang)), card(b, lang)):
            assert words in html
        assert STATES["unverified"][lang == "pt"] not in project(b, lang)
    assert words not in project(block("unverified"), lang)


@pytest.mark.parametrize("state,seen", [("unfinished", True), ("unknown", True), ("verified", False), ("unverified", False), ("failed", False)])
def test_what_the_user_must_decide_is_never_hidden_in_the_details(state, seen):
    words = page(f"up1(installWords({json.dumps(last(state))}))")
    assert (words in outside_details(project(block(state)))) is seen


def test_a_missing_history_is_said():
    assert "installs.json" not in project(block("verified"))
    for problem in ("unreadable", "unwritable"):
        assert "installs.json" in project({**block("verified"), "history": problem})


def test_the_plan_says_whether_the_install_will_be_verified():
    plan = {"ok": True, "branch": "main", "commands": [], "method": "compose", "verify": {"command": "curl <x>", "timeout": 90}}
    html = page(f"installPlanHtml({json.dumps(plan)})")
    assert "curl &lt;x&gt;" in html and "90 s" in html and "will not be verified" not in html
    assert "will not be verified" in page(f"installPlanHtml({json.dumps({**plan, 'verify': None})})")


def test_the_card_says_what_happened_to_the_install():
    assert "its verification failed" in card(block(back=BACK), land_state="verify-failed")
    assert "its verification did not finish" in card(block("unfinished"), land_state="unfinished")
    late = card(block(back=BACK))                      # integrated after that install: still to install, and the notice is there too
    assert "still to be installed" in late and "git switch main" in late
    failed = card(block("failed"))
    assert "The last install failed:" in failed and "The last install failed:" not in card(block("unknown"))


# ---- «Verify again»
VPLAN = {"ok": True, "problems": [], "command": "curl x", "timeout": 120, "commit": "c1c1c1c1c1c1", "subject": "feat: <b>", "branch": "main", "unknown": False,
         "expect": {"commit": "c"}}


def test_verify_again_takes_two_clicks():
    b = block(can_verify=True)
    first = project(b)
    assert 'data-insact="vplan"' in first and 'data-insact="vgo"' not in first and 'data-insact="plan"' in first
    second = project(b, vplan=VPLAN)
    assert 'data-insact="vgo"' in second and 'data-insact="vplan"' not in second and 'data-insact="plan"' not in second
    for text in ("curl x", "120 s", "c1c1c1c1c1c1", "feat: &lt;b&gt;", "Is this commit the one running now?"):
        assert text in second
    bad = project(b, vplan={**VPLAN, "ok": False, "problems": ["install again"]})
    assert 'data-insact="vgo"' not in bad and "install again" in bad
    on_card = card(b, land_state="verify-failed")
    assert 'data-act="land-verify"' in on_card and "data-go" not in on_card
    assert re.search(r'data-act="land-verify" data-go="1"', card(b, land_state="verify-failed", vplan=VPLAN))


@pytest.mark.parametrize("b,plan", [(block(can_verify=False), None), (block(can_verify=True, busy="compose"), None), (block(can_verify=True), {"ok": True, "commands": []})])
def test_verify_again_is_only_offered_when_it_can_run(b, plan):
    assert "vplan" not in project(b, plan=plan)


def test_after_an_unknown_result_installing_again_comes_first():
    html = project(block("unknown", can_verify=True))
    assert re.search(r'btn pri"[^>]*data-insact="plan"', html) and not re.search(r'btn pri"[^>]*data-insact="vplan"', html)
    assert "Installing again is the safer choice" in project(block("unknown", can_verify=True), vplan={**VPLAN, "unknown": True})


def test_the_page_sends_only_the_confirmed_verification_plan():
    a = SRC.index("async function installAction")
    body = SRC[a:SRC.index("async function dockerAction")]
    assert "expect:PJ.verify.expect" in body
    act = SRC[SRC.index('if(act==="land-verify")'):SRC.index('if(act==="followup")')]
    assert "expect:ui.vplan.expect" in act and "confirm:true" in act


def test_every_sentence_of_the_notices_is_translated():
    pt = _pt_dict()
    said = set()
    for n in ("verifyFailHtml", "installNoticeHtml", "installPlanHtml", "verifyPlanHtml", "pjInstall", "landInstallHtml", "installWords", "installView"):
        said |= {x for x in re.findall(r'"((?:[^"\\]|\\.)*)"', _fn(n)) if re.search(r"[a-z] [a-z]", x) and "<" not in x and "=" not in x}
    assert said and not [x for x in said if x not in pt and not x.startswith(("pj", "cnote", "acts", "junc", "docker", "btn ", "pstt "))]
