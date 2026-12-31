"""The code analysis on the server: the project page's block, its actions, and the address that opens a page without the token.
A real HTTP server in this process; Archify is the stand-in of test_analysisrun."""
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import analysisrun  # noqa: E402
import archify  # noqa: E402
import chief  # noqa: E402
import codelangs  # noqa: E402
import documents  # noqa: E402
import projectpage  # noqa: E402
from i18n import translate  # noqa: E402
from test_analysisrun import Bench  # noqa: E402
from test_documents import commit, head, make_repo, record  # noqa: E402
from test_integrate import _g  # noqa: E402

pytestmark = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")
DASHBOARD_CSP = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'"


class Web:
    """The dashboard's server on a free port, with two projects: Alfa (Bench's repo) and Beta."""

    def __init__(self, bench, server, monkeypatch, tmp_path):
        self.b, self.s, self.mp = bench, server, monkeypatch
        self.beta = make_repo(tmp_path / "two" / "repo", {"z.py": "9"})
        self.projects = [{"name": "Alfa", "path": str(bench.repo), "domain": "d", "hub": None}, {"name": "Beta", "path": str(self.beta), "domain": "d", "hub": None}]
        monkeypatch.setattr(chief, "load_projects", lambda: self.projects)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        monkeypatch.setattr(server, "PORT", self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def request(self, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8"), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8"), dict(e.headers)

    def get(self, path, **headers):
        return self.request("GET", path, headers={k.replace("_", "-"): v for k, v in headers.items()})

    def post(self, body, lang="en"):
        status, text, _ = self.request("POST", "/api/project/document", body, {
            "Content-Type": "application/json", "X-Token": self.s.TOKEN, "X-Lang": lang, "Origin": f"http://127.0.0.1:{self.port}"})
        return status, json.loads(text)

    def block(self, name="Alfa", lang="en"):
        status, text, _ = self.get(f"/api/project?name={quote(name)}", X_Token=self.s.TOKEN, X_Lang=lang)
        assert status == 200, text
        return json.loads(text)["diagrams"]

    def saved(self, repo=None, text="<p>hello</p>", **kw):
        """A document kept without running anything."""
        repo, page = repo or self.b.repo, self.b.home / "page.html"
        page.write_text(text, encoding="utf-8")
        return self.b.store.save(str(repo), record(repo, **{"commit": head(repo), **kw}), page)["id"]

    def open(self, doc, name="Alfa"):
        status, out = self.post({"name": name, "action": "open", "id": doc})
        assert status == 200, out
        return out["url"]


@pytest.fixture
def w(tmp_path, monkeypatch):
    import server as s
    bench = Bench(tmp_path, monkeypatch)
    monkeypatch.setattr(chief, "HOME", bench.home)
    monkeypatch.setattr(chief, "STATE", bench.home / "state")
    monkeypatch.setattr(chief, "sessions_checked", lambda: [])
    monkeypatch.setattr(s, "DEMO", False)
    monkeypatch.setattr(s, "DOCS", bench.store)
    monkeypatch.setattr(s, "RUNS", bench.runs)
    monkeypatch.setattr(s, "TICKETS", documents.Tickets())
    monkeypatch.setattr(s, "DOC_FACTS", projectpage.TtlCache(60))
    monkeypatch.setattr(s, "GIT_CACHE", projectpage.GitCache())
    web = Web(bench, s, monkeypatch, tmp_path)
    yield web
    bench.release()
    for doc, job in list(bench.runs._jobs.items()):
        bench.runs.cancel(job.path, doc)
        bench.runs.wait(doc, 10)
    web.httpd.shutdown()
    web.httpd.server_close()
    archify.shutil.rmtree(bench.temp, ignore_errors=True)


# ---------------------------------------------------------------- opening a page
def test_a_document_opens_with_its_ticket(w):
    url = w.open(w.saved())
    status, text, headers = w.get(url, Sec_Fetch_Dest="iframe")
    assert (status, text) == (200, "<p>hello</p>") and headers["Content-Type"].startswith("text/html")
    assert w.s.TOKEN not in url


def test_a_bad_expired_or_foreign_ticket_is_404(w):
    now = [0.0]
    w.mp.setattr(w.s, "TICKETS", documents.Tickets(clock=lambda: now[0]))
    one, two = w.saved(), w.saved(lang="ts")
    url = w.open(one)
    ticket = url.rsplit("/", 1)[1]
    missing = w.get("/nothing-here")[:2]
    assert missing[0] == 404
    for bad in (f"/document/{one}/wrong", f"/document/{two}/{ticket}", f"/document/{one}/", f"/document/{one}", f"/document/../{ticket}",
                f"/document/{one}/{ticket}/x", f"/document/{one}/{w.s.TOKEN}", f"/document/{one}/wrong?t={w.s.TOKEN}"):
        assert w.get(bad)[:2] == missing, bad
    assert w.get(url)[0] == 200
    now[0] = 301
    assert w.get(url)[:2] == missing


def test_the_token_is_never_in_the_document_response(w):
    status, text, headers = w.get(w.open(w.saved(text="<p>__TOKEN__</p>")))
    assert status == 200 and "__TOKEN__" in text and w.s.TOKEN not in text + json.dumps(headers)


def test_a_document_does_not_open_as_a_page_of_its_own(w):
    url = w.open(w.saved())
    assert w.get(url, Sec_Fetch_Dest="document")[0] == 404 and w.get(url, Sec_Fetch_Dest="iframe")[0] == 200


def test_the_document_csp_and_the_dashboard_csp(w):
    _, _, h = w.get(w.open(w.saved()))
    rules = dict((r.strip().split(" ", 1) + [""])[:2] for r in h["Content-Security-Policy"].split(";"))
    assert rules["sandbox"] == "allow-scripts" and rules["default-src"] == "'none'" and rules["connect-src"] == "'none'"
    assert rules["form-action"] == rules["base-uri"] == "'none'" and rules["frame-ancestors"] == "'self'"
    assert h["Referrer-Policy"] == "no-referrer" and h["Cache-Control"] == "no-store"
    assert w.get("/")[2]["Content-Security-Policy"] == DASHBOARD_CSP and "Referrer-Policy" not in w.get("/")[2]


# ---------------------------------------------------------------- the block
def no_git(w):
    w.projects[0]["path"] = str(w.b.home)


def not_installed(w):
    archify.shutil.rmtree(archify.folder(w.b.home))


def altered(w):
    (archify.folder(w.b.home) / "x").write_text("", encoding="utf-8")


def no_node(w):
    which = archify.shutil.which
    w.mp.setattr(archify.shutil, "which", lambda n, *a, **k: None if n == "node" else which(n, *a, **k))


def no_commits(w):
    empty = w.b.home / "empty"
    empty.mkdir()
    _g(empty, "init", "-q")
    w.projects[0]["path"] = str(empty)


def no_language(w):
    w.projects[0]["path"] = str(make_repo(w.b.home / "dart", {"a.dart": "", "README.md": ""}))


@pytest.mark.parametrize("break_it,reason,pt", [
    (no_git, "This project does not use git", "Este projeto não usa git"),
    (not_installed, archify.MISSING, "Archify não instalada: chief.py archify install <pasta>"),
    (altered, archify.CHANGED, "A Archify instalada não é a versão fixada: não corre"),
    (no_node, archify.NO_NODE, "Node.js não encontrado"),
    (no_commits, "This project has no commits yet", "Este projeto ainda não tem commits"),
    (no_language, "No language that can be analysed here (Python, TypeScript/JavaScript, Java, Kotlin)",
     "Nenhuma linguagem que se possa analisar aqui (Python, TypeScript/JavaScript, Java, Kotlin)")])
def test_the_block_says_why_it_is_off(w, break_it, reason, pt):
    break_it(w)
    assert w.block()["reason"] == reason and w.block(lang="pt")["reason"] == pt
    status, out = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": ""})
    assert (status, out["error"]) == (400, reason) and w.b.runs._jobs == {}


def test_the_row_carries_that_no_import_was_linked(w):
    w.saved(unlinked=True)
    assert w.block()["rows"][0]["unlinked"] is True


def test_the_block_proposes_what_has_no_document_yet(w):
    commit(w.b.repo, {"web/a.ts": "", "web/b.ts": ""})
    got = w.block()
    assert got["reason"] == "" and got["branch"] == "main" and got["rows"] == [] and got["langs"] == list(codelangs.LANGS)
    assert got["proposals"] == [{"lang": "py", "folder": "", "files": 3}, {"lang": "ts", "folder": "web", "files": 2}]
    w.saved()
    got = w.block()
    assert [p["lang"] for p in got["proposals"]] == ["ts"] and [r["lang"] for r in got["rows"]] == ["py"]
    assert got["rows"][0]["fresh"] == {"state": "same", "changed": 0, "passed": 0} and got["rows"][0]["files_n"] == 1


def test_an_old_document_still_opens_when_archify_is_missing(w):
    doc = w.saved()
    not_installed(w)
    got = w.block()
    assert got["reason"] and got["rows"][0]["id"] == doc and w.get(w.open(doc))[0] == 200


def test_generating_shows_the_document(w):
    status, out = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": "app"})
    assert status == 200 and out["diagrams"]["rows"][0]["run"]["state"] in analysisrun.LIVE
    doc = out["diagrams"]["rows"][0]["id"]
    assert w.b.runs.wait(doc, 20)
    row = w.block()["rows"][0]
    assert row["commit"] == head(w.b.repo) and "run" not in row and row["cost"] == 0 and "app/b.py" not in json.dumps(row)
    assert "<title>app</title>" in w.get(w.open(doc))[1]


def test_generate_refuses_unknown_languages_and_folders(w):
    for body in ({"lang": "cobol"}, {}, {"lang": ["py"]}, {"lang": "py", "folder": "../two"}, {"lang": "py", "folder": "/etc"}, {"lang": "py", "folder": "nope"},
                 {"lang": "py", "folder": {}}):
        status, out = w.post({"name": "Alfa", "action": "generate", **body})
        assert status == 400 and out["error"] in codelangs.MESSAGES, body
    assert w.post({"name": "Alfa", "action": "delete"})[1]["error"] == "unknown action"
    assert w.post({"name": "Nope", "action": "generate", "lang": "py"})[1]["error"] == "project not found"
    assert w.b.store.list(str(w.b.repo)) == []


def test_asking_twice_is_refused_and_a_run_can_be_cancelled(w):
    w.b.hold()
    doc = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": ""})[1]["diagrams"]["rows"][0]["id"]
    assert w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": ""}, lang="pt") == (400, {"error": "esta análise já está a ser gerada"})
    assert w.post({"name": "Alfa", "action": "cancel", "id": doc})[0] == 200 and w.b.runs.wait(doc, 20)
    assert w.block()["rows"][0]["run"]["state"] == "cancelled"


def test_an_id_of_another_project_is_refused(w):
    doc = w.saved()
    w.b.hold()
    running = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": "app"})[1]["diagrams"]["rows"]
    live = next(r["id"] for r in running if r.get("run"))
    for body in ({"action": "open", "id": doc}, {"action": "cancel", "id": live}, {"action": "open", "id": "../x"}, {"action": "open"}, {"action": "cancel", "id": ["x"]}):
        assert w.post({"name": "Beta", **body}) == (404, {"error": "document not found"}), body
    assert w.post({"name": "Alfa", "action": "open", "id": live})[0] == 404            # it has no page yet
    assert live in w.b.runs._jobs and not w.b.runs._jobs[live].stop.is_set()


def test_a_new_version_shows_its_own_state_at_once(w):
    old = head(w.b.repo)
    commit(w.b.repo, {"a.py": "changed"})
    w.saved(commit=old)
    assert w.block()["rows"][0]["fresh"] == {"state": "changed", "changed": 1, "passed": 1}
    w.saved()
    assert w.block()["rows"][0]["fresh"] == {"state": "same", "changed": 0, "passed": 0}


def test_a_renamed_project_keeps_its_documents(w):
    doc = w.saved()
    w.projects[0]["name"] = "Gama"
    assert w.block("Gama")["rows"][0]["id"] == doc and w.get(w.open(doc, "Gama"))[0] == 200


def test_no_process_data_leaves_the_server(w):
    w.b.hold()
    out = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": ""})[1]
    w.b.started(1)
    for got in (out["diagrams"], w.block()):
        text = json.dumps(got)
        assert not [k for k in analysisrun.PRIVATE if f'"{k}"' in text] and str(w.b.home) not in text and str(w.b.temp) not in text and str(w.b.repo) not in text


def test_a_reason_is_shown_in_the_page_language(w):
    w.b.mode("nopage")
    doc = w.post({"name": "Alfa", "action": "generate", "lang": "py", "folder": ""})[1]["diagrams"]["rows"][0]["id"]
    assert w.b.runs.wait(doc, 20)
    assert w.block()["rows"][0]["run"]["reason"] == analysisrun.NO_PAGE
    assert w.block(lang="pt")["rows"][0]["run"]["reason"] == translate(analysisrun.NO_PAGE, "pt") != analysisrun.NO_PAGE


def test_every_message_has_a_translation(w):
    for msg in (*archify.MESSAGES, *analysisrun.MESSAGES, *codelangs.MESSAGES, *w.s.DIAGRAM_MESSAGES):
        filled = msg.format(67)
        assert translate(filled, "pt") != filled, msg


def test_the_server_recovers_the_runs_after_opening_the_port():
    src = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
    main = src[src.index("def main()"):]
    assert main.index("ThreadingHTTPServer(") < main.index("FEATURES.recover_junctions()") < main.index("RUNS.recover()")
