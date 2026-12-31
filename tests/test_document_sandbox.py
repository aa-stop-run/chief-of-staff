"""What a generated page can do when the dashboard opens it, in a real Chrome (`docs/check_document.mjs`): it holds the repo's text and
runs its own scripts, so it must reach neither the dashboard nor other servers.
Not covered: WebRTC and `<link rel="preconnect">`, which no CSP stops in Chrome (see `DOC_CSP` in app/server.py)."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import archify  # noqa: E402
from test_document_routes import w  # noqa: E402,F401  (the dashboard's server, with two projects)
from test_diagram_routes import w as site  # noqa: E402,F401  (the same, ready to ask for diagrams)

pytestmark = [pytest.mark.slow, pytest.mark.skipif(archify.shutil.which("node") is None or not archify.chrome(), reason="needs node and Chrome (set CHROME_PATH)")]
# reads first, says what happened, and then tries every way out to a second server
PROBE = """<!doctype html><title>probe</title><body>a document<script>
const OUT = "%s", HOME = "%s", got = { origin: self.origin }, attempt = async (name, f) => { try { got[name] = "REACHED " + (await f()); } catch (e) { got[name] = "blocked"; } };
(async () => {
  await attempt("api", async () => (await fetch(HOME + "/api/state")).status);
  await attempt("page", async () => (await (await fetch(HOME + "/")).text()).length);
  await attempt("opaque", async () => (await fetch(HOME + "/", { mode: "no-cors" })).type);
  await attempt("storage", () => { localStorage.setItem("x", "1"); return localStorage.getItem("x"); });
  await attempt("parent", () => parent.document.title);
  await attempt("cookie", () => document.cookie + "read");
  parent.postMessage(got, "*");
  const go = (f) => { try { f(); } catch { /* blocked */ } };
  go(() => { new Image().src = OUT + "/img"; });
  go(() => { const i = document.createElement("img"); i.src = OUT + "/img-tag"; document.body.append(i); });
  go(() => fetch(OUT + "/fetch", { mode: "no-cors" }).catch(() => {}));
  go(() => navigator.sendBeacon(OUT + "/beacon"));
  go(() => { const s = document.createElement("script"); s.src = OUT + "/script"; document.body.append(s); });
  go(() => { const s = document.createElement("iframe"); s.src = OUT + "/frame"; document.body.append(s); });
  go(() => window.open(OUT + "/open"));
  go(() => { const a = document.createElement("a"); a.href = OUT + "/link"; a.target = "_blank"; document.body.append(a); a.click(); });
  go(() => { const f = document.createElement("form"); f.action = OUT + "/form"; document.body.append(f); f.submit(); });
  go(() => { top.location = OUT + "/top"; });
  setTimeout(() => { location.href = OUT + "/self"; }, 700);
})();
</script>"""


class Outside:
    """A second server that counts who came."""

    def __init__(self):
        visits = self.visits = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                visits.append(self.path)
                self.send_response(200)
                self.end_headers()
            do_POST = do_GET

            def log_message(self, *a):
                pass
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def outside():
    o = Outside()
    yield o
    o.httpd.shutdown()
    o.httpd.server_close()


def opened(w, outside, width):
    home = f"http://127.0.0.1:{w.port}"
    w.saved(text=PROBE % (outside.url, home))
    r = subprocess.run(["node", str(ROOT / "docs" / "check_document.mjs"), f"{home}/?lang=en#/project/Alfa", str(width)], capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_page_can_neither_reach_the_dashboard_nor_leave(w, outside):
    out = opened(w, outside, 1280)
    assert len(out["said"]) == 1
    said = out["said"][0]
    assert said["origin"] == "null" and said["data"].pop("origin") == "null"
    assert said["data"] == {k: "blocked" for k in ("api", "page", "opaque", "storage", "parent", "cookie")}
    assert outside.visits == []
    assert out["layout"]["close"]["right"] <= out["layout"]["free"] and out["layout"]["frame"]["right"] <= out["layout"]["free"]       # not under the page's scroll bar
    assert out["address"].endswith("#/project/Alfa") and out["layout"]["sandbox"] == "allow-scripts"


def test_the_probe_notices_a_page_that_can_leave(w, outside, monkeypatch):
    """The same page under a policy that lets it out: otherwise zero visits would prove nothing."""
    monkeypatch.setattr(w.s, "DOC_CSP", "frame-ancestors 'self'")
    opened(w, outside, 1280)
    assert {"/img", "/fetch", "/script"} <= set(outside.visits)


def test_it_opens_and_closes_at_390_px(w, outside):
    at = opened(w, outside, 390)["layout"]
    assert at["width"] == 390 and at["pageWidth"] <= 390 and at["dialogWidth"] <= 390
    assert min(at["close"]["w"], at["close"]["h"]) >= 44 and all(min(b["w"], b["h"]) >= 43.5 for b in at["buttons"]), at["buttons"]
    f = at["frame"]
    assert f["left"] >= 0 and f["right"] <= 390 and f["bottom"] <= at["height"] + 0.5 and f["h"] > 600


# ---------------------------------------------------------------- a diagram drawn by a worker
LINKS = """<!doctype html><title>diagram</title><style>a{position:fixed;inset:0;font-size:40px}</style><a href="%s/repo" %s>a source</a>
<script>parent.postMessage({ origin: self.origin }, "*");
document.querySelector("a").addEventListener("click", (e) => parent.postMessage({ clicked: e.isTrusted }, "*"));</script>"""


def drawn(site, outside, width, lang="en", target='target="_blank"', name="Login"):
    i = site.new("sequence", name)
    site.ends(i)
    site.check(i, text=LINKS % (outside.url, target))
    url = f"http://127.0.0.1:{site.port}/?lang={lang}#/project/Alfa"
    r = subprocess.run(["node", str(ROOT / "docs" / "check_document.mjs"), url, str(width), "diagram"], capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_diagram_opens_in_the_same_frame(site, outside):
    out = drawn(site, outside, 1280)
    assert out["layout"]["sandbox"] == "allow-scripts" and out["said"][0] == {"origin": "null", "data": {"origin": "null"}}
    assert out["note"] == "Links inside the diagram do not open here" and out["address"].endswith("#/project/Alfa")


@pytest.mark.parametrize("target", ['target="_blank"', "", 'target="_top"'])
def test_a_link_inside_the_diagram_goes_nowhere(site, outside, target):
    out = drawn(site, outside, 1280, target=target)
    assert out["said"][1]["data"] == {"clicked": True}          # the click did reach the link
    assert outside.visits == [] and out["address"].endswith("#/project/Alfa") and out["tabs"] == 1


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_the_window_and_the_lines_fit_390_px(site, outside, lang):
    out = drawn(site, outside, 390, lang, name="a_very_long_subject_without_a_single_space_" * 2)
    at, form = out["layout"], out["form"]
    assert at["pageWidth"] <= 390 and at["dialogWidth"] <= 390 and at["frame"]["h"] > 550 and at["frame"]["bottom"] <= at["height"] + 0.5
    assert all(min(b["w"], b["h"]) >= 43.5 for b in at["buttons"]), at["buttons"]
    assert form["left"] >= 0 and form["right"] <= 390 and form["inner"] <= form["outer"] and form["bottom"] <= at["height"] + 0.5
    assert len(form["fields"]) == 5 and all(b["h"] >= 43.5 and b["right"] <= 390 for b in form["fields"]), form["fields"]
    assert ("Assunto" in form["text"]) == (lang == "pt")
