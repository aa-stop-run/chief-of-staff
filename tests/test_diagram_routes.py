"""The diagrams on the server: asking for one, what the page is told, opening the new one and removing. A real HTTP server and the
server's own `Features`; the worker writes its files by hand and Archify is the stand-in of diagram_bench."""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_document_routes import Web, archify, chief, commit, documents, head, make_repo, projectpage, record, translate  # noqa: I001 - it prepares sys.path
import diagramcheck as dc  # noqa: E402
import diagramrun  # noqa: E402
import document_flow  # noqa: E402
import gates  # noqa: E402
from diagram_bench import Fake  # noqa: E402
from test_document_flow import ME  # noqa: E402
from test_integrate import _g  # noqa: E402

pytestmark = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")
ORIGIN = "https://user:hunter2@example.com/private/alfa.git"
ASK = '[{"id":"P1","title":"t","text":"q","options":[{"label":"a"},{"label":"b"}]}]'


def drawing_repo(path, files=None):
    repo = make_repo(path, files or {"a.py": "1", "app/b.py": "2"})
    _g(repo, "remote", "add", "origin", ORIGIN)
    return repo


class Site(Web):
    """The dashboard with the project Alfa (Python, with an `origin`) and Beta; `calls` are the workers launched."""

    def __init__(self, tmp_path, monkeypatch, s):
        home = tmp_path / "home"
        self.fake, self.calls, self.live = Fake(tmp_path, home, monkeypatch), [], set()
        bench = SimpleNamespace(home=home, repo=drawing_repo(tmp_path / "one" / "repo"), store=documents.Store(home / "state"))
        super().__init__(bench, s, monkeypatch, tmp_path)
        self.fs = s.FEATURES
        self.run = diagramrun.Verifier(home, lambda: s.FEATURES, chief.secret_paths, timeout=20, poll_s=0.05)
        for name, value in {"root": home / "state", "_launch": self.launch, "_is_active": lambda i: i in self.live, "_is_busy": lambda i: i in self.live, "_grace": 0,
                            "_on_release": self.live.discard, "_verifier": self.run, "_on_launch": lambda *a, **k: None, "_limit": None, "_api_error": lambda i: None,
                            "_resume": None, "_pipes": {}, "_making": {}, "_has_vault": False, "_slots": None, "_resolve": None}.items():
            monkeypatch.setattr(self.fs, name, value)

    def launch(self, project, task, model, dirs, **kw):
        self.calls.append({"task": task, "model": model, **kw})
        self.live.add(f"w{len(self.calls)}")
        return {"id": f"w{len(self.calls)}", "name": "w"}

    def ask(self, kind="architecture", subject="Login", lang="en", **kw):
        return self.post({"name": "Alfa", "action": "request", "type": kind, "subject": subject, **kw}, lang)

    def new(self, *a, **kw):
        status, out = self.ask(*a, **kw)
        assert status == 200, out
        return out["request"]

    def feature(self, i, action, body=None):
        status, text, _ = self.request("POST", f"/api/features/{i}/{action}", body or {}, {
            "Content-Type": "application/json", "X-Token": self.s.TOKEN, "Origin": f"http://127.0.0.1:{self.port}"})
        return status, json.loads(text)

    def ends(self, i, questions="[]", text="page"):
        d = self.fs._dir(i)
        (d / "candidate.json").write_text(json.dumps({"text": text, "components": [{"sources": [{"path": "a.py", "line": 1}]}]}), encoding="utf-8")
        (d / "questions.json").write_text(questions, encoding="utf-8")
        self.live.clear()
        self.fs.list()

    def check(self, i, verdict=dc.Verdict(dc.PASSED), text="the new page"):
        got = self.fs.document_begin(ME)
        assert got["fid"] == i
        page = Path(got["dir"]) / "check" / "diagram.html"
        page.parent.mkdir(exist_ok=True)
        page.write_text(text, encoding="utf-8")
        assert self.fs.document_end(i, got["run"], got["sha"], verdict._replace(page=gates.file_sha(page)))

    def shown(self, i):
        return next(f for f in self.s._shown(self.fs.list(), {"Alfa", "Beta"}, "")[0] if f["id"] == i)

    def row(self):
        return next(r for r in self.block()["rows"] if r["kind"] != "analysis")


@pytest.fixture
def w(tmp_path, monkeypatch):
    import server as s
    monkeypatch.setattr(s, "DEMO", False)
    monkeypatch.setattr(archify, "chrome", lambda: "/usr/bin/a-browser")
    monkeypatch.setattr(chief, "ROOT", Path("/opt/chief"))
    monkeypatch.setattr(chief, "sessions_checked", lambda: [])
    site = Site(tmp_path, monkeypatch, s)
    monkeypatch.setattr(chief, "HOME", site.b.home)
    monkeypatch.setattr(chief, "STATE", site.b.home / "state")
    monkeypatch.setattr(chief, "diagram_rules_ok", lambda: True)
    monkeypatch.setattr(s, "DOCS", site.b.store)
    monkeypatch.setattr(s, "RUNS", SimpleNamespace(start=lambda *a: None, cancel=lambda *a: False))
    monkeypatch.setattr(s, "TICKETS", documents.Tickets())
    monkeypatch.setattr(s, "DOC_FACTS", projectpage.TtlCache(60))
    monkeypatch.setattr(s, "GIT_CACHE", projectpage.GitCache())
    monkeypatch.setattr(s, "LEDGER", SimpleNamespace(load=lambda: {}))
    yield site
    site.httpd.shutdown()
    site.httpd.server_close()
    site.fake.close()


# ---------------------------------------------------------------- asking for one
def test_a_diagram_is_asked_for_at_the_commit_of_that_moment(w):
    commit(w.b.repo, {"a.py": "new"})
    status, out = w.ask("sequence", "  The   login ", lang="pt")
    f = w.shown(out["request"])
    assert status == 200 and f["title"] == "Sequência: The login" and f["document"]["commit"] == head(w.b.repo) and f["document"]["branch"] == "main"
    assert out["diagrams"]["diagrams"] == [{"request": f["id"], "kind": "sequence", "subject": "The login", "status": "working", "verifying": False}]
    assert len(w.calls) == 1 and (w.fs._dir(f["id"]) / "source" / "app" / "b.py").is_file()


def test_the_page_cannot_name_a_folder_or_a_commit(w):
    i = w.new(commit="0" * 40, path=str(w.beta), branch="x")
    f = w.shown(i)
    assert f["path"] == str(w.b.repo) and f["document"]["commit"] == head(w.b.repo) and f["document"]["branch"] == "main"


def test_the_general_route_refuses_the_type(w):
    status, text, _ = w.request("POST", "/api/features", {"project": "Alfa", "title": "t", "desc": "d", "kind": "document"}, {
        "Content-Type": "application/json", "X-Token": w.s.TOKEN, "Origin": f"http://127.0.0.1:{w.port}"})
    assert (status, json.loads(text)["error"]) == (400, "a diagram is asked for on the project's page") and w.fs.list() == []


def test_a_sequence_needs_a_subject(w):
    assert w.ask("sequence", " ") == (400, {"error": "a sequence diagram needs a subject"})
    for body in ({"type": "gantt"}, {"type": ["sequence"], "subject": "x"}, {"type": "sequence", "subject": {"a": 1}}, {"type": "sequence", "subject": "x" * 121}, {}):
        assert w.post({"name": "Alfa", "action": "request", **body})[0] == 400, body
    assert w.fs.list() == [] and w.calls == []


def test_the_same_diagram_is_not_asked_for_twice(w):
    w.new()
    assert w.ask("architecture", "LOGIN", lang="pt") == (400, {"error": translate("this diagram is already being made", "pt")})
    assert w.new("architecture", "Another") and len(w.calls) == 2


def test_only_a_model_of_the_menu_can_be_chosen(w):
    assert w.ask(phase_models={"build": "gpt-9"})[0] == 400 and w.fs.list() == []
    w.mp.setattr(chief, "models", lambda: ["opus"])
    i = w.new(phase_models={"build": "opus"})
    assert w.shown(i)["phase_models"] == {"build": "opus"} and w.calls[0]["model"] == "opus"


def test_the_server_gives_the_worker_its_three_commands(w):
    w.mp.setattr(chief, "HOME", Path("/data"))
    allow, _ = w.fs._tools_for_step({"phase": "build"}, "document")
    cmd = chief.diagram_command()
    assert [r for r in allow if "archify.py" in r] == [f"Bash({cmd} {c}:*)" for c in ("guide", "draft", "build")]
    w.mp.setattr(chief, "HOME", w.b.home)
    i = w.new()
    assert chief.diagram_command() in w.calls[0]["task"] and w.calls[0]["cwd"] == str(w.fs._dir(i))


# ---------------------------------------------------------------- what the page is told
def no_chrome(w):
    w.mp.setattr(archify, "chrome", lambda: "")


def no_origin(w):
    _g(w.b.repo, "remote", "remove", "origin")


def local_origin(w):
    _g(w.b.repo, "remote", "set-url", "origin", str(w.beta))


def long_rule(w):
    w.mp.setattr(chief, "diagram_rules_ok", lambda: False)


@pytest.mark.parametrize("break_it,reason", [(no_chrome, "NO_CHROME"), (no_origin, "NO_ORIGIN"), (local_origin, "NO_ORIGIN"), (long_rule, "LONG_PATH")])
def test_each_type_has_its_own_reason(w, break_it, reason):
    break_it(w)
    got, why = w.block(), getattr(w.s, reason)
    assert got["reason"] == "" and got["diagram_reason"] == why and w.block(lang="pt")["diagram_reason"] == translate(why, "pt") != why
    assert w.ask() == (400, {"error": why}) and w.fs.list() == []


def test_without_a_language_to_analyse_the_diagrams_still_work(w):
    w.projects[0]["path"] = str(drawing_repo(w.b.home / "dart", {"a.dart": ""}))
    got = w.block()
    assert got["reason"] == w.s.NO_LANGUAGE and got["diagram_reason"] == "" and got["commit"] == head(Path(w.projects[0]["path"]))
    assert w.new()


def test_both_say_when_git_or_archify_is_missing(w):
    archify.shutil.rmtree(archify.folder(w.b.home))
    got = w.block()
    assert got["reason"] == got["diagram_reason"] == archify.MISSING
    w.projects[0]["path"] = str(w.b.home)
    got = w.block()
    assert got["reason"] == got["diagram_reason"] == w.s.NO_GIT and got["commit"] == "" and got["diagrams"] == []


def test_the_origin_is_never_shown(w):
    i = w.new()
    w.ends(i)
    text = json.dumps([w.block(), w.shown(i), w.get("/api/state", X_Token=w.s.TOKEN)[1]])
    assert "example.com" not in text and "hunter2" not in text


def test_checking_shows_as_working_and_is_not_a_decision(w):
    i = w.new()
    w.ends(i)
    f = w.shown(i)
    assert f["status"] == "working" and f["verifying"] is True and w.fs.list()[0]["status"] == "awaiting"
    assert w.block()["diagrams"][0]["verifying"] is True and w.block()["diagrams"][0]["status"] == "working"
    assert w.feature(i, "approve") == (400, {"error": document_flow.CHECKING})
    assert next(r for r in w.s.project_rows() if r["name"] == "Alfa")["attention"] == 2          # working, not «waits for you»
    w.check(i, dc.Verdict(dc.MACHINE, "Chrome did not start"))
    w.check(i, dc.Verdict(dc.MACHINE, "Chrome did not start"))
    f = w.shown(i)
    assert f["status"] == "awaiting" and "verifying" not in f and f["doc"]["state"] == "error"
    status, out = w.feature(i, "verify-again")
    assert status == 200 and out["status"] == "working" and out["verifying"] is True and w.feature(i, "verify-again")[0] == 400


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_the_reason_on_a_card_is_in_the_language_of_the_page(w, lang):
    i = w.new()
    w.ends(i, ASK)
    w.check(i, dc.Verdict(dc.REFUSED, dc.LOGO))
    status, text, _ = w.request("GET", "/api/state", None, {"X-Token": w.s.TOKEN, "X-Lang": lang})
    card = next(f for f in json.loads(text)["features"] if f["id"] == i)
    assert status == 200 and translate(dc.LOGO, "pt") != dc.LOGO and card["doc"]["reason"] == translate(dc.LOGO, lang)


def test_process_data_never_leaves_the_server(w):
    i = w.new()
    w.ends(i)
    got = w.fs.document_begin({**ME, "tmp": str(w.fake.temp / "x")})
    w.fs.document_note(i, got["run"], {"pid": 7, "pid_start": "9"})
    answers = [w.shown(i), w.block(), w.feature(i, "cancel")[1]]
    for text in map(json.dumps, answers):
        assert not [k for k in document_flow.PRIVATE if f'"{k}"' in text] and str(w.fake.temp) not in text


def test_a_failed_request_says_why_it_was_refused(w):
    i = w.new()
    (w.fs._dir(i) / "refusal.json").write_text('{"reason": "two arrows cross"}', encoding="utf-8")
    w.live.clear()
    f = w.shown(i)
    assert f["status"] == "failed" and w.s._card_extras(f, {}, [f])["refusal"] == "two arrows cross"


# ---------------------------------------------------------------- opening and removing
def test_until_it_closes_the_old_diagram_is_served(w):
    i = w.new()
    w.ends(i)
    w.check(i, text="the old page")
    doc = w.row()["id"]
    assert w.shown(i)["status"] == "done" and w.get(w.open(doc))[1] == "the old page"
    j = w.new()
    w.ends(j, ASK)
    w.check(j)
    assert w.get(w.open(doc))[1] == "the old page" and w.shown(j)["status"] == "awaiting"
    assert w.feature(j, "approve")[0] == 200 and w.get(w.open(doc))[1] == "the new page" and len(w.block()["rows"]) == 1


def test_the_new_diagram_opens_only_while_it_waits_and_is_the_checked_one(w):
    i = w.new()
    ask = {"name": "Alfa", "action": "open_new", "request": i}
    assert w.post(ask)[0] == 404
    w.ends(i, ASK)
    assert w.post(ask)[0] == 404                                          # it is being checked
    w.check(i)
    status, out = w.post(ask)
    got = w.get(out["url"], Sec_Fetch_Dest="iframe")
    assert status == 200 and got[:2] == (200, "the new page") and got[2]["Content-Security-Policy"] == w.s.DOC_CSP
    assert w.get(out["url"], Sec_Fetch_Dest="document")[0] == 404
    assert w.post({**ask, "name": "Beta"})[0] == 404 and w.post({**ask, "request": "../x"})[0] == 404 and w.post({**ask, "request": ["x"]})[0] == 404
    (w.fs._dir(i) / "check" / "diagram.html").write_text("swapped", encoding="utf-8")
    assert w.post(ask)[0] == 404


def test_removing_and_when_it_is_refused(w):
    i = w.new()
    w.ends(i)
    w.check(i)
    doc = w.row()["id"]
    remove = {"name": "Alfa", "action": "remove", "id": doc}
    j = w.new()
    assert w.post(remove) == (400, {"error": w.s.IN_USE}) and w.row()["id"] == doc
    w.feature(j, "cancel")
    assert w.post({**remove, "name": "Beta"})[0] == 404
    status, out = w.post(remove)
    assert status == 200 and out["diagrams"]["rows"] == [] and w.post(remove) == (404, {"error": "document not found"})      # the second tab

    live, failed = w.saved(), documents.doc_id(str(w.b.repo), "analysis", "", "ts", "")
    base = {"path": str(w.b.repo), "lang": "py", "folder": "", "at": 1.0, "reason": ""}
    w.b.store.set_run(str(w.b.repo), live, {**base, "state": "running"})
    w.b.store.set_run(str(w.b.repo), failed, {**base, "lang": "ts", "state": "failed"})
    assert w.post({**remove, "id": live}) == (400, {"error": w.s.IN_USE})
    assert w.post({**remove, "id": failed})[0] == 200 and [r["id"] for r in w.block()["rows"]] == [live]
    w.b.store.set_run(str(w.b.repo), live, None)
    assert w.post({**remove, "id": live})[1]["diagrams"]["rows"] == []


def test_a_new_diagram_of_the_same_commit_shows_its_own_state(w):
    old = head(w.b.repo)
    page = w.b.home / "p.html"
    page.write_text("x", encoding="utf-8")
    commit(w.b.repo, {"a.py": "changed"})
    rec = {**record(w.b.repo, commit=old), "kind": "architecture", "id": "a" * 16, "lang": "en"}
    w.b.store.save(str(w.b.repo), rec, page)
    assert w.row()["fresh"]["state"] == "changed"
    w.b.store.save(str(w.b.repo), {**rec, "files": ["app/b.py"], "at": 2.0}, page)
    assert w.row()["fresh"]["state"] != "changed"


@pytest.mark.parametrize("cost,unpriced", [(1.25, False), (0.0, True), (0.5, True)])
def test_the_cost_is_on_the_line_and_an_unpriced_model_is_not_free(w, cost, unpriced):
    i = w.new()
    ledger = {"w1": {"request": i, "project": "Alfa", "models": {"m": {"cost_usd": cost, "unpriced_messages": int(unpriced)}}}}
    w.mp.setattr(w.s, "LEDGER", SimpleNamespace(load=lambda: ledger, refresh=lambda *a: None))
    w.ends(i)
    w.check(i)
    assert (w.row()["cost"], w.row()["unpriced"]) == (cost, unpriced)
    ledger["w1"]["models"]["m"]["cost_usd"] = cost + 1
    w.s._measure_costs()
    assert w.row()["cost"] == cost + 1


# ---------------------------------------------------------------- the ticker, the vault and the demo
def one_round(w, monkeypatch, noted):
    class Stop(BaseException):
        pass
    naps, me = [], threading.get_ident()

    def sleep(s):
        if threading.get_ident() != me:                                   # a thread another test left behind: its naps are not the ticker's
            return time.sleep(s)
        naps.append(1)
        if len(naps) > 1:
            raise Stop
    monkeypatch.setattr(w.s, "time", SimpleNamespace(**{**vars(time), "sleep": sleep}))
    for name in ("_refresh_usage", "build_state", "_reconcile", "_measure_costs"):
        monkeypatch.setattr(w.s, name, lambda: None)
    monkeypatch.setattr(chief, "refresh_health", lambda: None)
    monkeypatch.setattr(w.s.SESSIONS, "heartbeat", lambda: None)
    monkeypatch.setattr(chief, "vault_enabled", lambda: True)
    for name in ("ONBOARD", "CURATOR", "MAPPER"):
        monkeypatch.setattr(w.s, name, SimpleNamespace(tick=lambda: None, poke=lambda: None, status=lambda: {}))
    monkeypatch.setattr(w.s, "SANITIZER", SimpleNamespace(note_closed=noted.extend, tick=lambda: None))
    pokes = []
    monkeypatch.setattr(w.s, "DOCRUN", SimpleNamespace(poke=lambda: pokes.append(1)))
    with pytest.raises(Stop):
        w.s._ticker()
    return pokes


def test_closing_a_diagram_does_not_queue_a_vault_check(w, monkeypatch):
    i = w.new()
    w.ends(i)
    w.check(i)
    noted = []
    assert one_round(w, monkeypatch, noted) == [1] and noted == [] and w.fs.list()[0]["status"] == "done"
    assert not (w.fs._dir(i) / "source").exists()                         # the ticker removes the copies of a closed one


def test_the_demo_refuses(w):
    w.mp.setattr(w.s, "DEMO", True)
    assert w.ask() == (400, {"error": w.s.DEMO_ANALYSIS}) and w.block() is None


def test_the_server_recovers_the_checks_after_opening_the_port():
    src = Path(__import__("server").__file__).read_text(encoding="utf-8")
    main = src[src.index("def main()"):]
    assert main.index("ThreadingHTTPServer(") < main.index("DOCRUN.recover()") < main.index("target=_ticker")


def test_every_message_has_a_translation(w):
    for msg in (*dc.MESSAGES, *diagramrun.MESSAGES, *document_flow.MESSAGES, *w.s.DIAGRAM_MESSAGES):
        filled = msg.replace("{0}", "x").replace("{}", "x")
        assert translate(filled, "pt") != filled, msg
