"""The phone layout of the dashboard (index.html): helpers in the `// <review>` region run with node, and static checks of the CSS and markup."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = Path(__file__).resolve().parent.parent / "app" / "index.html"
SRC = HTML.read_text(encoding="utf-8")
CSS = SRC[SRC.index("<style>"):SRC.index("</style>")]
PHONE = "@media (max-width:640px)"
COARSE = "@media (pointer:coarse)"
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def call(expr: str, prelude: str = ""):
    code = ("const tt=s=>s;\n" + SRC[SRC.index("// <review>"):SRC.index("// </review>")]
            + f"\n{prelude}\nconsole.log(JSON.stringify({expr}))")
    r = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def media_block(css: str, head: str) -> str:
    """The body of the (last) `@media` block that starts with `head`, braces balanced."""
    start = css.rindex(head)
    i, depth = css.index("{", start), 0
    for j in range(i, len(css)):
        depth += {"{": 1, "}": -1}.get(css[j], 0)
        if depth == 0:
            return css[i + 1:j]
    raise AssertionError(f"unbalanced {head}")


def outside_media(css: str) -> str:
    """The CSS with every `@media` block removed."""
    out, i = [], 0
    while True:
        m = css.find("@media", i)
        if m < 0:
            return "".join(out) + css[i:]
        out.append(css[i:m])
        j, depth = css.index("{", m), 0
        for k in range(j, len(css)):
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            if depth == 0:
                i = k + 1
                break


# ---------------------------------------------------------------- helpers (AC6, R6)
@node
@pytest.mark.parametrize("win,ok", [
    ("null", False),
    ("{}", False),
    ("{Notification:function(){this.close=()=>{}}}", True),
])
def test_can_notify(win, ok):
    assert call(f"canNotify({win},false)") is ok


@node
def test_can_notify_never_builds_a_notification_and_respects_a_known_failure():
    # A6: no probe on load (an old Firefox asked for permission from the constructor); a failure seen before keeps the button hidden
    prelude = "let made=0;function N(){made++;this.close=()=>{};}N.permission='default';"
    assert call("[canNotify({Notification:N},false),canNotify({Notification:N},true),made]", prelude) == [True, False, 0]


@node
def test_probe_notify_tells_a_throwing_constructor_apart():
    # AC6: Chrome on Android has `Notification` but its constructor throws; the probe runs only after the user's tap
    assert call('probeNotify(function(){throw new TypeError("Illegal constructor")})') is False
    prelude = "let closed=0;function N(){this.close=()=>{closed++;};}"
    assert call("[probeNotify(N),closed]", prelude) == [True, 1]


@node
def test_usage_line_sums_up_the_session_and_the_plan():
    fmt = "{d:s=>Math.round(s/60)+'m',m:x=>'$'+x.toFixed(2)}"
    plan = "{connected:true,windows:{five_hour:{percent:41.6},seven_day:{percent:18}}}"
    assert call(f"usageLine({{active_s:600,cost_usd:1.5}},{plan},{fmt})") == "10m · $1.50 · 5h 42% · 7d 18%"
    assert call(f"usageLine({{active_s:60,cost_usd:0,unpriced:true}},null,{fmt})") == "1m · $0.00+"
    assert call(f"usageLine(null,null,{fmt})") == ""


@node
def test_toast_bottom_clears_the_action_row():
    # A5: the toast sits 8 px above the row's top, whatever the row's height; without a row the CSS decides
    assert call("toastBottom(435,500)") == 73
    assert call("toastBottom(380,500)") == 128
    assert call("toastBottom(null,500)") is None


@node
def test_what_the_closed_project_filter_says():
    t = "(s,v)=>s.replace('{n}',(v||{}).n)"
    assert [call(f"pickLabel({p},{t})") for p in ("[]", "['A']", "['A','B']", "['A','B','C']")] == ["All projects", "A", "A, B", "3 projects"]


# ---------------------------------------------------------------- wiring (AC7, R10, R5, R3)
def test_returning_to_the_tab_reloads():
    assert 'document.addEventListener("visibilitychange",()=>{if(!document.hidden)load();});' in SRC


def test_notify_uses_the_feature_check_and_no_silent_catch_is_left():
    assert 'NOTIFY_OK=canNotify(window,notifyBroken())' in SRC
    assert "probeNotify(Notification)" in SRC[SRC.index('$("notifBtn").addEventListener'):]
    assert "catch(_){}}" not in SRC[SRC.index("function noteWaiting"):SRC.index("function noteWaiting") + 2000]
    assert "notifyFailed()" in SRC


def test_the_header_has_a_more_menu_and_the_filter_has_a_phone_row():
    assert re.search(r'<button class="btn" id="moreBtn" type="button" aria-expanded="false" aria-controls="topBar" aria-label="More">', SRC)
    assert '<div class="bar" id="topBar">' in SRC
    assert re.search(r"<main>\s*<div id=\"phoneFilter\"></div>", SRC)
    assert 'matchMedia("(max-width:640px)")' in SRC


def test_the_offline_message_is_kept_on_phones():
    # A1: `.stats>*:not(.need)` is hidden on phones, so the offline stat must be a `.need` one
    line = next(l for l in SRC.splitlines() if 'tt("No connection to the server")' in l and "stats" in l)
    assert 'class="stat need hot off"' in line
    assert ".stat.off strong{" in media_block(CSS, PHONE)


def test_the_menu_has_the_session_and_costs_entry():
    # A2: the session button and the plan meters are hidden on phones; the «⋯» menu leads to the same dialog
    bar = SRC[SRC.index('<div class="bar" id="topBar">'):SRC.index("</div>\n</div></div>")]
    assert re.search(r'<button class="btn" id="costsBtn" type="button" hidden data-hint-m', bar)
    assert "#costsBtn{display:none}" in outside_media(CSS)
    assert "#costsBtn{display:" in media_block(CSS, PHONE)
    assert 'e.target.closest("#sessBtn,.meter-btn,#costsBtn")' in SRC or '$("costsBtn").addEventListener("click",openCosts)' in SRC


def test_a_tab_tap_closes_the_menu():
    # A4: the tabs are in `.top` but outside `#topBar`
    js = SRC[SRC.index("function setMenu"):SRC.index("function placeFilter")]
    assert 'e.target.closest(".tabs a")' in js


def test_the_small_targets_found_on_the_phone_are_enlarged():
    coarse = media_block(CSS, COARSE)
    assert "summary.m" in coarse
    assert "a.fp.plink{display:inline-block" in coarse


def test_helper_text_is_marked_on_the_tooltip_only_buttons():
    for bid in ("notifBtn", "curBtn", "vhCheck", "vmBtn"):
        assert re.search(rf'id="{bid}"[^>]*data-hint-m', SRC), bid


# ---------------------------------------------------------------- CSS stays inside the media queries (AC5, R1, R2, R7, R13)
def test_phone_rules_stay_inside_media_queries():
    flat = outside_media(CSS)
    assert "#moreBtn{display:none}" in flat and "#phoneFilter{display:none}" in flat
    for needle in ("100dvh", "[data-hint-m]", ".bar.open", "safe-area-inset-bottom"):
        assert needle not in flat, needle
    phone = media_block(CSS, PHONE)
    for needle in ("#moreBtn{display:inline-flex", "#phoneFilter{display:block", "100dvh", "[data-hint-m]::after", ".bar.open"):
        assert needle in phone, needle
    coarse = media_block(CSS, COARSE)
    assert "min-height:44px" in coarse and "min-width:44px" in coarse


def test_the_phone_blocks_come_last_so_they_win():
    tail = CSS[CSS.rindex(PHONE):]
    assert COARSE in CSS[CSS.rindex("@media (prefers-reduced-motion:reduce){.pjdoc"):]
    assert tail.count("@media") == 1


def test_phone_text_is_at_least_12px():
    phone = media_block(CSS, PHONE)
    sizes = [float(s) for s in re.findall(r"font-size:(\d+(?:\.\d+)?)px", phone)]
    assert sizes and min(sizes) >= 12


# ---------------------------------------------------------------- manifest (R15)
def test_the_page_links_the_manifest():
    assert '<link rel="manifest" href="/manifest.webmanifest">' in SRC
    assert '<meta name="viewport" content="width=device-width, initial-scale=1' in SRC
    assert '<meta name="theme-color"' in SRC


def test_the_manifest_file_is_valid():
    m = json.loads((HTML.parent / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert m["start_url"] == "/" and m["display"] == "standalone" and m["icons"][0]["src"] == "/logo.svg"
