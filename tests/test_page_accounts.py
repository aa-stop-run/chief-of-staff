"""The limits of each Claude account on the dashboard, the account of a card's worker and the command that opens its session."""
import json
import re
import subprocess

from test_page_mobile import SRC, call, node

FMT = "{d:s=>Math.round(s/3600)+'h',m:x=>'$'+x.toFixed(2)}"
OK = {"percent": 41.6, "level": "ok", "expired": False, "resets_in_s": 3600}


def acc(name="Conta 1", **kw):
    return {"name": name, "active": False, "logged_out": False, "blocked_in_s": None, "connected": True, "age_s": 60,
            "windows": {"five_hour": OK, "seven_day": {**OK, "percent": 18}}, **kw}


NO_DATA = {"connected": False, "age_s": None, "windows": {"five_hour": None, "seven_day": None}}


def words(a):
    return call(f"accountWords({json.dumps(a)},(s,v)=>s.replace('{{t}}',v&&v.t),s=>Math.round(s/3600)+'h')")


@node
def test_what_is_said_of_each_account():
    assert words(acc()) == ""
    assert words(acc(blocked_in_s=7200)) == "at the limit, resets in 2h"
    assert words(acc(logged_out=True, blocked_in_s=7200)) == "logged out: log in to use it"
    assert words(acc(**NO_DATA)) == "no numbers yet"
    assert words(acc(blocked_in_s=7200, **NO_DATA)) == "at the limit, resets in 2h"


@node
def test_the_phone_line_names_both_accounts():
    plan = {"connected": True, "windows": {}, "accounts": [acc(blocked_in_s=7200), acc("Conta 2", **NO_DATA)]}
    assert call(f"usageLine(null,{json.dumps(plan)},{FMT})") == "Conta 1: 5h 42%, 7d 18% · Conta 2"


@node
def test_a_nearly_used_allowance_matters_only_when_no_other_account_is_free():
    full = {"connected": True, "windows": {"five_hour": {**OK, "percent": 95}}}
    both = {**full, "accounts": [acc(active=True), acc("Conta 2")]}
    alone = {**full, "accounts": [acc(active=True), acc("Conta 2", logged_out=True)]}
    assert [call(f"planNearlyUsed({json.dumps(p)})") for p in (full, both, alone)] == [True, False, True]


def drawn(plan, expr="planMeters(P)", lang="en"):
    """The page's own markup, with its translations."""
    def cut(start, end):
        i = SRC.index(start)
        return SRC[i:SRC.index(end, i)]
    code = "\n".join([cut("const PT = {", "\n};") + "\n};", f"const LANG={json.dumps(lang)};", cut("const tt=(en,v)", "\n"), cut("const esc=s", "\n"),
                      "const fmtDuration=s=>s+'s',fmtMoney=x=>'$'+x;", cut("// <review>", "// </review>"), cut("const PLAN_LABEL=", "\nfunction limitBanner"),
                      cut("function planSection(", "\nfunction renderCosts"), f"const P={json.dumps(plan)};console.log(JSON.stringify({expr}))"])
    r = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


TWO = {"connected": True, "age_s": 60, "windows": acc()["windows"],
       "accounts": [acc(blocked_in_s=7200), acc("Conta <2>", active=True, **NO_DATA)]}


@node
def test_meters_for_two_accounts():
    html = drawn(TWO)
    assert html.count('class="meter-btn acct') == 2 and html.index("Conta 1") < html.index("Conta &lt;2&gt;") and "<2>" not in html
    assert html.count('class="meter ') == 2 and "at the limit, resets in 7200s" in html and "no numbers yet" in html
    assert len(re.findall(r'class="meter-btn acct on"', html)) == 1 and html.index("acct on") > html.index("Conta 1")


@node
def test_both_are_in_the_costs_dialog_also_in_portuguese():
    html = drawn(TWO, "planSection(P)", "pt")
    assert "no limite, recomeça daqui a 7200s" in html and "ainda sem números" in html and "em uso" in html and "há 60s" in html


@node
def test_how_to_connect_is_said_while_no_account_has_numbers():
    none = {**NO_DATA, "accounts": [acc(**NO_DATA), acc("Conta 2", **NO_DATA)], "setup": {"snippet": {"statusLine": 1}}}
    assert "statusLine" in drawn(none, "planSection(P)") and "statusLine" not in drawn(TWO, "planSection(P)")


@node
def test_one_account_looks_as_today():
    one = {"connected": True, "age_s": 60, "windows": acc()["windows"]}
    assert drawn(one).startswith('<button class="meter-btn" type="button" id="plan_five_hour"') and "acct" not in drawn(one)
    assert drawn({**NO_DATA}) == ""


@node
def test_the_command_to_open_a_session_carries_its_account():
    assert call("[attachCmd('aa',{aa:'X=1 claude attach aa'}),attachCmd('bb',{aa:'x'}),attachCmd('bb')]") == [
        "X=1 claude attach aa", "claude attach bb", "claude attach bb"]
    page = SRC[SRC.index("</style>"):]
    assert not re.search(r"""["']claude attach ["']\+(?!id)""", page)            # every place goes through attachCmd
