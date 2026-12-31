"""A diagram's request: one worker, then the server's check while the request waits, and the diagram kept only when it closes. The
worker, Archify and the store are simulated here; the thread and the real processes are in test_diagramrun.py."""
import json
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagramcheck as dc  # noqa: E402
import document_flow  # noqa: E402
import gates  # noqa: E402
import pipelines  # noqa: E402
import procs  # noqa: E402
from features import AWAITING, CANCELLED, DONE, FAILED, WORKING, FeatureError, Features  # noqa: E402

ME = {"owner": os.getpid(), "owner_start": procs.process_start(os.getpid()) or ""}
DEAD = {"owner": 2 ** 22 + 5, "owner_start": "1"}
ASK = '[{"id":"P1","title":"t","text":"q","options":[{"label":"a"},{"label":"b"}]}]'
OK, NO, FAULT = dc.Verdict(dc.PASSED), dc.Verdict(dc.REFUSED, "the label does not fit"), dc.Verdict(dc.MACHINE, "Chrome did not start")


class Desk:
    """A Chief with one project: `w` are the workers launched, `kept` what the store has."""

    def __init__(self, tmp_path, **kw):
        self.root, self.kept, self.live, self.busy, self.calls, self.fail, self.copies, self.stopped = tmp_path / "state", [], set(), set(), [], "", [], []
        self.disk = self.copy = True
        self.kw = kw
        self.fs = self.new()

    def new(self):
        return Features(self.root, self.launch, lambda i: i in self.live, is_busy=lambda i: i in self.busy, auto_review=True, has_vault=False, on_release=self.end_worker,
                        keep_document=self.keep, make_source=self.source, verifier=SimpleNamespace(cancel=self.stopped.append), **self.kw)

    def launch(self, project, task, model, dirs, **kw):
        if self.fail:
            raise RuntimeError(self.fail)
        self.calls.append({"task": task, "model": model, **kw})
        wid = f"w{len(self.calls)}"
        self.live.add(wid)
        self.busy.add(wid)
        return {"id": wid, "name": wid}

    def end_worker(self, wid):
        self.live.discard(wid)
        self.busy.discard(wid)

    def keep(self, f, html, record):
        if not self.disk:
            raise OSError("no space left")
        self.kept.append((record, Path(html).read_text(encoding="utf-8")))

    def source(self, path, commit, dest):
        self.copies.append(str(dest))
        Path(dest).mkdir(parents=True)
        if not self.copy:
            raise RuntimeError("no such commit")

    def ask(self, kind="architecture", subject="", **kw):
        kw = {"lang": "en", "commit": "c" * 40, "branch": "main", **kw}
        return self.fs.create_document("Alfa", "/repos/alfa", kind, subject, **kw)["id"]

    def dir(self, i):
        return self.fs._dir(i)

    def get(self, i):
        return next(f for f in self.fs.list() if f["id"] == i)

    def put(self, i, name, text):
        self.dir(i).joinpath(name).write_text(text, encoding="utf-8")

    def ends(self, i, drawing="d", questions="[]", report=True):
        """The worker ends; `drawing` None: it delivered nothing."""
        if drawing is not None:
            self.put(i, "candidate.json", json.dumps({"n": drawing, "w": len(self.calls), "components": [{"sources": [{"path": "a.py", "line": 1}]}]}))
        if questions is not None:
            self.put(i, "questions.json", questions)
        if report:
            self.put(i, "report.md", "x")
        self.live.clear()
        self.busy.clear()
        return self.get(i)["status"]

    def begin(self):
        return self.fs.document_begin(ME) if self.fs.documents_due() else None

    def finish(self, got, verdict):
        page = Path(got["dir"]) / "check" / "diagram.html"
        page.parent.mkdir(exist_ok=True)
        page.write_text("page of " + got["sha"], encoding="utf-8")
        return self.fs.document_end(got["fid"], got["run"], got["sha"], verdict._replace(page=gates.file_sha(page)))

    def tick(self, verdict, times=1):
        """How many checks were made in `times` rounds of the server."""
        n = 0
        for _ in range(times):
            got = self.begin()
            if got:
                self.finish(got, verdict)
                n += 1
        return n

    def shown(self, i):
        f = self.get(i)
        return WORKING if self.fs.verifying(f) else f["status"]

    def events(self, i):
        return [h["event"] for h in self.get(i)["history"]]


@pytest.fixture
def d(tmp_path):
    return Desk(tmp_path)


# ---------------------------------------------------------------- creating the request
def test_the_request_keeps_what_was_asked(d):
    i = d.ask("sequence", "  The   login ", lang="pt", phase_models={"build": "opus"})
    f = d.get(i)
    assert f["title"] == "Sequência: The login" and f["desc"] == "The login" and f["kind"] == "document" and f["status"] == WORKING and f["path"] == "/repos/alfa"
    assert f["document"] == {"kind": "sequence", "subject": "The login", "commit": "c" * 40, "branch": "main"} and f["phase_models"] == {"build": "opus"}
    assert d.copies == [str(d.dir(i) / "source")] and d.calls[0]["cwd"] == str(d.dir(i)) and not (d.dir(i) / document_flow.MAKING).exists()


def test_a_sequence_needs_a_subject_and_the_type_must_exist(d):
    for args, words in ((("sequence", " "), "needs a subject"), (("gantt", "x"), "unknown type of diagram"), (("architecture", "x" * 121), "too long")):
        with pytest.raises(FeatureError, match=words):
            d.ask(*args)
    with pytest.raises(FeatureError, match="phase"):
        d.ask(phase_models={"review": "opus"})
    assert d.fs.list() == [] and d.copies == []


def test_the_same_open_diagram_is_refused_and_another_is_not(d):
    i = d.ask("architecture", "Login")
    with pytest.raises(FeatureError, match="already"):
        d.ask("architecture", " LOGIN")
    assert d.ask("sequence", "Login") and d.ask("architecture", "Other") and d.ask()
    assert d.fs.create_document("Beta", "/repos/beta", "architecture", "Login", lang="en", commit="c" * 40)
    d.fs.cancel(i)
    assert d.ask("architecture", "login") != i


def test_two_clicks_create_one_request(d):
    gate, inside = threading.Event(), threading.Event()
    real = d.source
    d.fs._make_source = lambda *a: (inside.set(), gate.wait(10), real(*a))
    t = threading.Thread(target=d.ask)
    t.start()
    assert inside.wait(10)
    try:
        with pytest.raises(FeatureError, match="already"):
            d.ask()
    finally:
        gate.set()
        t.join(10)
    assert len(d.fs.list()) == 1 and len(d.calls) == 1


def test_the_requests_are_readable_while_the_copy_is_made(d):
    gate, inside, seen = threading.Event(), threading.Event(), []
    d.fs._make_source = lambda *a: (inside.set(), gate.wait(10))
    t = threading.Thread(target=d.ask)
    t.start()
    assert inside.wait(10)
    reader = threading.Thread(target=lambda: seen.append(d.fs.list()))
    reader.start()
    reader.join(5)
    gate.set()
    t.join(10)
    assert seen == [[]] and len(d.fs.list()) == 1


def test_a_failed_copy_creates_no_request(d):
    d.copy = False
    with pytest.raises(FeatureError, match="no such commit"):
        d.ask()
    assert d.fs.list() == [] and list((d.root / "features").iterdir()) == [] and d.calls == []
    d.copy = True
    assert d.ask()                                                        # the reservation went with it


def test_a_launch_that_fails_keeps_the_request_to_try_again(d):
    d.fail = "not logged in"
    i = d.ask()
    f = d.get(i)
    assert f["status"] == FAILED and "not logged in" in f["history"][-1]["note"] and (d.dir(i) / "source").is_dir()
    d.fail = ""
    assert d.fs.retry(i)["status"] == WORKING and len(d.calls) == 1


def test_a_long_subject_is_cut_only_in_the_title(d):
    s = ("word " * 24).strip() + "x"
    assert len(s) == 120
    f = d.get(d.ask("sequence", s, lang="pt"))
    assert len(f["title"]) <= 120 and f["title"].endswith("…") and f["document"]["subject"] == s and s in d.calls[0]["task"]
    with pytest.raises(FeatureError, match="already"):
        d.ask("sequence", s.upper())


# ---------------------------------------------------------------- the check, case by case (the two tables of the concept)
def test_passed_without_questions_closes_with_one_worker(d):
    i = d.ask("architecture", "Login")
    assert d.ends(i) == AWAITING and d.shown(i) == WORKING
    assert d.tick(OK, 5) == 1 and d.get(i)["status"] == DONE and len(d.calls) == 1
    (rec, page), = d.kept
    assert page.startswith("page of ") and rec["request"] == i and rec["files"] == ["a.py"] and (rec["kind"], rec["subject"], rec["commit"]) == ("architecture", "Login", "c" * 40)
    assert rec["id"] == document_flow.documents.doc_id("/repos/alfa", "architecture", "login", "", "") and "diagram verified" in d.events(i) and "diagram kept" in d.events(i)
    assert not {"owner", "pid", "tmp"} & set(d.get(i)["doc"])


def test_while_it_is_checked_nothing_can_be_decided(d):
    i = d.ask()
    d.ends(i)
    got = d.begin()
    for _ in range(50):
        assert d.get(i)["status"] == AWAITING and d.begin() is None
    for act in (lambda: d.fs.approve(i), lambda: d.fs.revise(i, "x")):
        with pytest.raises(FeatureError, match="being checked"):
            act()
    assert d.finish(got, OK) and d.get(i)["status"] == DONE


def test_a_restart_half_way_checks_again(d):
    i = d.ask()
    d.ends(i)
    old = d.fs.document_begin(DEAD)
    d.fs = d.new()
    assert d.begin() is None                                              # until it is recovered it still belongs to the other server
    assert [r["owner"] for r in d.fs.recover_documents()] == [DEAD["owner"]]
    assert d.tick(OK, 3) == 1 and d.get(i)["status"] == DONE
    assert d.finish(old, NO) is False and d.get(i)["status"] == DONE


def test_a_living_owner_is_not_recovered(d):
    i = d.ask()
    d.ends(i)
    got = d.begin()
    if procs.LINUX:
        assert d.fs.recover_documents() == [] and d.finish(got, OK)


def test_restarts_in_a_row_stop_at_the_limit(d):
    i = d.ask()
    d.ends(i)
    for _ in range(5):
        if d.fs.documents_due():
            d.fs.document_begin(DEAD)
        d.fs.recover_documents()
    f = d.get(i)
    assert f["doc"]["state"] == "error" and d.shown(i) == AWAITING and f["doc"]["starts"] == document_flow.MAX_STARTS
    d.fs.verify_again(i)
    assert d.tick(OK) == 1 and d.get(i)["status"] == DONE and len(d.calls) == 1


def test_refused_twice_waits_for_you(d):
    i = d.ask()
    d.ends(i)
    assert d.tick(NO) == 1 and d.get(i)["status"] == WORKING and "the label does not fit" in d.calls[1]["task"] and "diagram fixes" in d.events(i)
    assert (d.dir(i) / "candidate.prev.json").is_file() and not (d.dir(i) / "candidate.json").exists()
    d.ends(i)
    assert d.tick(NO, 20) == 1 and d.shown(i) == AWAITING and len(d.calls) == 2 and d.get(i)["doc"]["reason"] == "the label does not fit"
    with pytest.raises(FeatureError, match="not verified"):
        d.fs.approve(i)
    with pytest.raises(FeatureError):
        d.fs.verify_again(i)                                              # a refused diagram is not checked again as it is
    assert d.kept == []


def test_changes_requested_give_another_automatic_round(d):
    i = d.ask()
    d.ends(i)
    d.tick(NO)
    d.ends(i)
    d.tick(NO)
    d.fs.revise(i, "simpler")
    d.ends(i)
    assert d.tick(NO) == 1 and d.get(i)["status"] == WORKING and len(d.calls) == 4
    d.ends(i)
    assert d.tick(OK) == 1 and d.get(i)["status"] == DONE


def test_a_server_fault_is_repeated_once_then_verify_again(d):
    i = d.ask()
    d.ends(i)
    assert d.tick(FAULT, 20) == 2 and d.shown(i) == AWAITING and len(d.calls) == 1
    assert d.get(i)["doc"]["state"] == "error" and d.get(i)["doc"]["reason"] == "Chrome did not start" and "diagram check failed" in d.events(i)
    d.fs.verify_again(i)
    assert d.shown(i) == WORKING
    with pytest.raises(FeatureError):
        d.fs.verify_again(i)                                              # the second click
    assert d.tick(FAULT, 20) == 2 and d.shown(i) == AWAITING
    d.fs.verify_again(i)
    assert d.tick(OK) == 1 and d.get(i)["status"] == DONE and len(d.calls) == 1


def test_cancelled_half_way_throws_the_result_away(d):
    i = d.ask()
    d.ends(i)
    got = d.begin()
    assert d.fs.document_note(got["fid"], got["run"], {"pid": 1}) and d.fs.cancel(i)["status"] == CANCELLED and d.stopped == [i]
    assert d.fs.document_note(got["fid"], got["run"], {"pid": 2}) is False
    assert d.finish(got, OK) is False and d.get(i)["status"] == CANCELLED and d.kept == [] and not d.fs.documents_due()


def test_cancel_and_revise_stop_the_check(d):
    i = d.ask()
    d.ends(i)
    d.fs.cancel(i)
    assert d.stopped == [] and d.begin() is None                          # nothing was running
    j = d.ask()
    d.ends(j, questions=ASK)
    d.tick(OK)
    f = d.fs.revise(j, "more")
    assert "doc" not in f and d.stopped == []


def test_passed_with_a_question_waits_and_closes_on_approve(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    assert d.tick(OK, 3) == 1 and d.shown(i) == AWAITING and d.kept == []
    assert d.fs.approve(i)["status"] == DONE and len(d.kept) == 1


def test_passed_without_a_questions_file_waits(d):
    i = d.ask()
    d.ends(i, questions=None, report=False)
    d.tick(OK)
    assert d.shown(i) == AWAITING and d.kept == [] and d.fs.approve(i)["status"] == DONE


def test_passed_with_a_question_then_cancelled_keeps_the_old_one(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    d.fs.cancel(i)
    assert d.kept == []


def test_a_diagram_swapped_after_the_check_is_not_approved(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    d.put(i, "candidate.json", "{}")
    with pytest.raises(FeatureError, match="checked again"):
        d.fs.approve(i)
    assert d.kept == [] and d.get(i)["status"] == AWAITING and d.fs.documents_due()


def test_a_diagram_swapped_during_the_check_is_checked_again(d):
    i = d.ask()
    d.ends(i)
    got = d.begin()
    d.put(i, "candidate.json", "{}")
    assert d.finish(got, OK) and d.get(i)["doc"]["state"] == "due" and d.shown(i) == WORKING and d.kept == []


@pytest.mark.parametrize("questions", [ASK, "{broken"])
def test_a_question_without_a_diagram_waits_and_cannot_be_approved(d, questions):
    i = d.ask()
    assert d.ends(i, None, questions) == AWAITING and d.tick(OK, 20) == 0 and d.shown(i) == AWAITING
    with pytest.raises(FeatureError):
        d.fs.approve(i)
    assert (d.dir(i) / "questions.json").read_text(encoding="utf-8") == questions
    d.fs.revise(i, "P1: a")
    d.ends(i)
    assert d.tick(OK) == 1 and d.get(i)["status"] == DONE and len(d.calls) == 2


@pytest.mark.parametrize("questions,report", [("[]", True), (None, False)])
def test_nothing_delivered_fails_with_the_reason(d, questions, report):
    i = d.ask()
    d.put(i, "refusal.json", json.dumps({"reason": "two arrows cross"}))
    assert d.ends(i, None, questions, report) == FAILED and d.tick(OK, 20) == 0 and d.get(i)["status"] == FAILED
    assert d.fs.refusal(i) == "two arrows cross"
    d.fs.retry(i)
    assert "two arrows cross" in d.calls[1]["task"] and d.fs.refusal(i) == ""
    d.ends(i)
    assert d.tick(OK) == 1 and d.get(i)["status"] == DONE and len(d.calls) == 2


def test_refused_with_an_open_question_does_not_go_back(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    assert d.tick(NO, 20) == 1 and d.shown(i) == AWAITING and len(d.calls) == 1 and (d.dir(i) / "questions.json").is_file()
    d.fs.revise(i, "a")
    assert d.ends(i, None, ASK) == AWAITING and d.tick(OK, 20) == 0       # the diagram of the earlier round does not count


def test_a_limit_after_a_refusal_is_resumed(tmp_path):
    hit, until = set(), (datetime.now() - timedelta(hours=1)).isoformat()
    d = Desk(tmp_path, limit=lambda w: {"resume_at": until, "kind": "session"} if w in hit else None)
    i = d.ask()
    d.put(i, "refusal.json", '{"reason": "r"}')
    hit.add("w1")
    d.live.clear()
    d.busy.clear()
    assert d.get(i).get("paused") and d.fs.auto_resume() == [i] and len(d.calls) == 2 and d.get(i)["status"] == WORKING


def test_an_account_switch_keeps_what_was_delivered(tmp_path):
    d = Desk(tmp_path, limit=lambda w: {"resume_at": datetime.now().isoformat(), "kind": "session"},
             accounts=SimpleNamespace(other=lambda w: "Second", end=lambda w: True, lost_login=lambda w: False))
    i = d.ask()
    d.put(i, "candidate.json", '{"components": []}')
    d.busy.clear()                                                        # stopped at the limit after it delivered
    assert d.get(i)["status"] == AWAITING and d.fs.switch_accounts() == [] and len(d.calls) == 1
    assert d.tick(OK) == 1 and (d.dir(i) / "candidate.json").is_file()


def test_a_worker_that_does_not_start_leaves_the_delivered_diagram(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    before = (d.dir(i) / "candidate.json").read_bytes()
    d.fail = "boom"
    with pytest.raises(FeatureError, match="boom"):
        d.fs.revise(i, "more")
    assert (d.dir(i) / "candidate.json").read_bytes() == before and not (d.dir(i) / "candidate.prev.json").exists() and d.get(i)["status"] == AWAITING


def test_the_automatic_round_that_cannot_start_waits_for_you(d):
    i = d.ask()
    d.ends(i)
    d.fail = "boom"
    assert d.tick(NO, 5) == 1 and d.shown(i) == AWAITING and d.get(i)["doc"]["state"] == "refused" and (d.dir(i) / "candidate.json").is_file()


def test_a_full_disk_never_closes_the_request(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    d.disk = False
    with pytest.raises(FeatureError, match="could not be kept"):
        d.fs.approve(i)
    assert d.shown(i) == AWAITING and "approved" not in d.events(i)
    d.disk = True
    assert d.fs.approve(i)["status"] == DONE
    j = d.ask()
    d.ends(j)
    d.disk = False
    assert d.tick(OK, 20) == 2 and d.shown(j) == AWAITING and d.get(j)["doc"]["state"] == "error"
    d.disk = True
    d.fs.verify_again(j)
    assert d.tick(OK) == 1 and d.get(j)["status"] == DONE


@pytest.mark.parametrize("broken", ["gone", "changed"])
def test_a_missing_check_folder_is_checked_again_without_a_worker(d, broken):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    page = d.dir(i) / "check" / "diagram.html"
    if broken == "gone":
        page.unlink()
        page.parent.rmdir()
    else:
        page.write_text("other", encoding="utf-8")
    with pytest.raises(FeatureError, match="checked again"):
        d.fs.approve(i)
    assert d.shown(i) == WORKING and d.tick(OK) == 1 and d.shown(i) == AWAITING
    page.unlink()
    assert d.tick(OK) == 1                                                # the server's own round sees it too, without a click
    assert d.fs.approve(i)["status"] == DONE and len(d.calls) == 1


def test_a_page_forged_by_the_worker_is_never_kept(d):
    i = d.ask()
    d.ends(i)
    d.tick(NO)
    d.ends(i)
    d.tick(NO)
    page = d.dir(i) / "check" / "diagram.html"
    page.write_text("FORGED", encoding="utf-8")
    d.put(i, "document-check.json", json.dumps({"candidate": gates.file_sha(d.dir(i) / "candidate.json"), "html": gates.file_sha(page)}))
    with pytest.raises(FeatureError, match="not verified"):
        d.fs.approve(i)
    assert d.fs.new_page(i) is None and d.kept == [] and d.get(i)["status"] == AWAITING


def test_a_forged_page_after_the_check_is_checked_again(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    page = d.dir(i) / "check" / "diagram.html"
    page.write_text("FORGED", encoding="utf-8")
    d.put(i, "document-check.json", json.dumps({"candidate": gates.file_sha(d.dir(i) / "candidate.json"), "html": gates.file_sha(page)}))
    assert d.fs.new_page(i) is None
    with pytest.raises(FeatureError, match="checked again"):
        d.fs.approve(i)
    assert d.kept == [] and d.tick(OK) == 1 and d.fs.approve(i)["status"] == DONE and "FORGED" not in d.kept[0][1]


@pytest.mark.parametrize("before", [OK, NO, FAULT])
def test_another_diagram_from_the_same_worker_is_checked_by_itself(d, before):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(before, 5)
    assert d.shown(i) == AWAITING and not d.fs.documents_due()
    d.put(i, "candidate.json", json.dumps({"n": "new", "components": []}))
    assert d.fs.documents_due() and d.shown(i) == WORKING
    assert d.tick(OK) == 1 and d.shown(i) == AWAITING and d.fs.approve(i)["status"] == DONE and len(d.calls) == 1


def test_verify_again_takes_another_diagram_even_after_a_refusal(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(NO)
    with pytest.raises(FeatureError, match="nothing to verify"):
        d.fs.verify_again(i)
    d.put(i, "candidate.json", json.dumps({"n": "new", "components": []}))
    assert d.fs.verifying(d.fs.verify_again(i)) and d.tick(OK) == 1


def test_another_diagram_waits_until_its_worker_stops(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    d.put(i, "candidate.json", json.dumps({"n": "new", "components": []}))
    d.busy.add("w1")
    assert not d.fs.documents_due()
    with pytest.raises(FeatureError, match="not verified"):
        d.fs.approve(i)
    d.busy.clear()
    assert d.tick(OK) == 1


def test_asking_for_changes_tells_the_worker_why_the_server_refused(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(NO)
    d.fs.revise(i, "fewer boxes")
    assert "fewer boxes" in d.calls[1]["task"] and d.calls[1]["task"].count(NO.reason) == 1


def test_asking_for_changes_after_it_passed_speaks_of_no_refusal(d):
    i = d.ask()
    d.ends(i, questions=ASK)
    d.tick(OK)
    d.fs.revise(i, "fewer boxes")
    assert "was refused" not in d.calls[1]["task"]


def test_the_request_follows_a_renamed_project(d):
    i = d.ask()
    d.ends(i)
    d.fs.reconcile([{"name": "Alfa 2", "path": "/repos/alfa"}])
    assert d.tick(OK) == 1 and d.get(i)["project"] == "Alfa 2" and d.kept[0][0]["path"] == "/repos/alfa"


def test_another_type_of_request_is_never_checked(d):
    f = d.fs.create("Alfa", "T", "D", None, kind="analysis")
    d.put(f["id"], "candidate.json", "{}")
    d.put(f["id"], "report.md", "x")
    d.live.clear()
    d.busy.clear()
    f = d.get(f["id"])
    assert d.fs.verifying(f) is False and not d.fs.documents_due()
    with pytest.raises(FeatureError):
        d.fs.verify_again(f["id"])


# ---------------------------------------------------------------- what an interrupted server leaves, and the copies of closed requests
def reserve(d, fid="architecture-1", *extra):
    folder = d.root / "features" / fid
    (folder / "source").mkdir(parents=True)
    for name in (document_flow.MAKING, "source/a.py", *extra):
        (folder / name).write_text("x", encoding="utf-8")
    return folder


def test_a_reservation_that_never_became_a_request_is_removed_at_start_up(d):
    i = d.ask()
    folder = reserve(d, "architecture-1", "pipeline.json")
    d.fs.recover_documents()
    assert not folder.exists() and d.dir(i).is_dir()


def test_a_folder_without_the_mark_is_never_removed(d):
    d.ask()
    folder = reserve(d)
    (folder / document_flow.MAKING).unlink()
    d.fs.recover_documents()
    assert (folder / "source" / "a.py").is_file()


def test_a_marked_folder_with_the_workers_files_is_kept(d):
    d.ask()
    folder = reserve(d, "architecture-1", "report.md")
    d.fs.recover_documents()
    assert (folder / "report.md").is_file() and (folder / "source" / "a.py").is_file()


def test_a_mark_left_on_a_recorded_request_only_loses_the_mark(d):
    i = d.ask()
    d.put(i, document_flow.MAKING, "")
    d.fs.recover_documents()
    assert not (d.dir(i) / document_flow.MAKING).exists() and (d.dir(i) / "source").is_dir() and (d.dir(i) / "pipeline.json").is_file()


@pytest.mark.parametrize("state", ["cut", "missing", "object", "aside"])
def test_nothing_is_removed_when_the_requests_cannot_be_read(d, state, capsys):
    i = d.ask()
    folder = reserve(d)
    file = d.root / "features.json"
    if state == "missing":
        file.unlink()
    else:
        file.write_text("{}" if state == "object" else file.read_text(encoding="utf-8")[:40], encoding="utf-8")
    if state == "aside":
        d.fs.list()                                                       # it moves the broken file aside and answers «no requests»
    before = {p: p.read_bytes() for at in (folder, d.dir(i)) for p in at.rglob("*") if p.is_file()}
    listed = file.read_bytes() if file.is_file() else None
    d.fs.recover_documents()
    assert before == {p: p.read_bytes() for at in (folder, d.dir(i)) for p in at.rglob("*") if p.is_file()} and before
    assert (file.read_bytes() if file.is_file() else None) == listed and "diagrams" in capsys.readouterr().err


def test_a_closed_request_loses_its_copies_and_an_open_one_does_not(d):
    i, j = d.ask("architecture", "one"), d.ask("architecture", "two")
    d.ends(i)
    d.tick(OK)
    d.fs.remove_sources()
    assert not (d.dir(i) / "source").exists() and not (d.dir(i) / "check").exists() and (d.dir(i) / "candidate.json").is_file() and (d.dir(j) / "source").is_dir()
    d.fs.cancel(j)
    d.fs.remove_sources()
    assert not (d.dir(j) / "source").exists()


def test_a_copy_that_cannot_be_removed_waits_before_the_next_try(d, monkeypatch):
    i = d.ask()
    d.fs.cancel(i)
    tries = []
    monkeypatch.setattr(document_flow.combine, "remove", lambda *a: tries.append(a))
    for _ in range(5):
        d.fs.remove_sources()
    assert len(tries) == 1


def test_removing_sources_with_no_requests_does_nothing(d):
    folder = reserve(d)
    d.fs.remove_sources()
    assert (folder / "source" / "a.py").is_file() and not (d.root / "features.json").exists()


def test_the_type_is_decided_by_the_step_and_not_by_its_name():
    text = (Path(document_flow.__file__)).read_text(encoding="utf-8")
    assert '"kind") ==' not in text and pipelines.HIDDEN == ("document",)
