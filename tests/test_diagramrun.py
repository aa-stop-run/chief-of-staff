"""The server's check of a diagram, in its own thread: the machine's turn first, then the request. Real git, real processes and the real
`Features`; Archify is a stand-in (tests/diagram_bench.py) and the worker writes its files by hand."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import archify  # noqa: E402
import chief  # noqa: E402
import diagramrun  # noqa: E402
import documents  # noqa: E402
import procs  # noqa: E402
from diagram_bench import Fake  # noqa: E402
from features import AWAITING, CANCELLED, DONE, WORKING, Features  # noqa: E402
from test_analysisrun import until  # noqa: E402
from test_archify import holder  # noqa: E402
from test_documents import commit, head, make_repo  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
pytestmark = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")


class Bench:
    def __init__(self, tmp_path, monkeypatch):
        self.home = tmp_path / "home"
        self.fake = Fake(tmp_path, self.home, monkeypatch)
        self.repo = make_repo(tmp_path / "Alfa", {"a.py": "1", "app/b.py": "2"})
        self.live, self.n, self.kept = set(), 0, []
        self.run = diagramrun.Verifier(self.home, lambda: self.fs, chief.secret_paths, timeout=20, poll_s=0.05)
        self.fs = Features(self.home / "state", self.launch, lambda i: i in self.live, auto_review=True, has_vault=False, on_release=self.live.discard,
                           keep_document=lambda f, html, rec: self.kept.append((rec, Path(html).read_text(encoding="utf-8"))),
                           make_source=lambda p, c, d: documents.make_source(p, c, d, chief.secret_paths), verifier=self.run)

    def launch(self, *a, **kw):
        self.n += 1
        self.live.add(f"w{self.n}")
        return {"id": f"w{self.n}", "name": "w"}

    def ask(self, subject="Login"):
        i = self.fs.create_document("Alfa", str(self.repo), "architecture", subject, "en", head(self.repo), "main")["id"]
        self.deliver(i)
        return i

    def deliver(self, i, questions="[]"):
        d = self.fs._dir(i)
        c = self.get(i)["document"]["commit"]
        (d / "candidate.json").write_text(json.dumps({"n": self.n, "meta": {"repository": {"revision": c}}, "components": [{"sources": [{"path": "a.py", "line": 1}]}]}), encoding="utf-8")
        (d / "questions.json").write_text(questions, encoding="utf-8")
        self.live.clear()

    def get(self, i):
        return next(f for f in self.fs.list() if f["id"] == i)

    def go(self, i, state=None, timeout=20):
        """Poke until the request leaves the check."""
        def done():
            self.fs.list()
            self.run.poke()
            f = self.get(i)
            return f if (f["status"] == state if state else not self.fs.verifying(f)) else None
        return until(done, timeout)

    def idle(self):
        until(lambda: not self.run._working)
        assert list(self.fake.temp.iterdir()) == []
        with archify.turn(self.home, 5, threading.Event(), poll_s=0.05):
            pass


@pytest.fixture
def b(tmp_path, monkeypatch):
    x = Bench(tmp_path, monkeypatch)
    yield x
    x.fake.gate.write_text("", encoding="utf-8")
    for f in x.fs._load():
        x.run.cancel(f["id"])
    until(lambda: not x.run._working)
    x.fake.close()


def test_a_good_diagram_is_kept_and_its_request_closes(b):
    i = b.ask()
    f = b.go(i, DONE)
    (rec, page), = b.kept
    assert "<title>diagram</title>" in page and rec["files"] == ["a.py"] and b.fake.ran("finalize") == 1 and b.n == 1
    assert not set(diagramrun.document_flow.PRIVATE) & set(f["doc"])
    ran = b.fake.log.read_text(encoding="utf-8")
    assert "--candidate-sha256" in ran and "showcase" in ran and "--repo-root" in ran
    b.idle()


def test_the_page_has_no_folder_of_the_chief(b):
    i = b.ask()
    d = b.fs._dir(i)
    got = json.loads((d / "candidate.json").read_text(encoding="utf-8"))
    (d / "candidate.json").write_text(json.dumps({**got, "note": [str(d / "source"), str(b.home)]}), encoding="utf-8")
    b.go(i, DONE)
    assert str(b.home) not in b.kept[0][1] and "Alfa" in b.kept[0][1]


def test_a_refusal_goes_back_once_and_its_reason_has_no_folders(b):
    b.fake.mode("refuse")
    i = b.ask()
    f = b.go(i, WORKING)
    assert b.n == 2 and "the label does not fit" in f["doc"]["reason"] and str(b.fake.temp) not in json.dumps(f)
    b.deliver(i)
    assert b.go(i)["status"] == AWAITING and b.n == 2 and b.fake.ran("finalize") == 2
    b.idle()


@LINUX
def test_a_taken_turn_spends_no_attempt(b):
    p = holder(b.home)
    try:
        i = b.ask()
        for _ in range(20):
            b.fs.list()
            b.run.poke()
            time.sleep(0.02)
        assert b.fs.verifying(b.get(i)) and b.fake.ran("finalize") == 0 and not b.get(i).get("doc")
    finally:
        p.kill()
        p.wait()
    b.go(i, DONE)
    assert b.fake.ran("finalize") == 1


def test_cancelled_while_it_waits_for_the_turn(b):
    with archify.turn(b.home, 0, threading.Event()):
        i = b.ask()
        b.fs.list()
        b.run.poke()
        assert b.fs.cancel(i)["status"] == CANCELLED
    until(lambda: not b.run._working)
    assert b.fake.ran("finalize") == 0


@LINUX
def test_cancelling_ends_the_processes_and_frees_the_turn(b):
    b.fake.mode("hang")
    i = b.ask()
    b.fs.list()
    b.run.poke()
    until(lambda: list(b.fake.temp.glob("chief-ax-*/up")))
    pid = b.get(i)["doc"]["pid"]
    assert procs.group_alive(pid)
    assert b.fs.cancel(i)["status"] == CANCELLED
    until(lambda: not procs.group_alive(pid))
    b.idle()
    assert b.get(i)["status"] == CANCELLED and b.kept == []


def test_cancelled_between_the_start_and_the_process_stops_at_once(b):
    b.fake.mode("hang")
    i = b.ask()
    b.fs.list()
    real = b.fs.document_note
    b.fs.document_note = lambda *a: (b.fs.cancel(i), real(*a))[1]
    began = time.monotonic()
    b.run.poke()
    b.idle()
    assert time.monotonic() - began < 15 and b.get(i)["status"] == CANCELLED


def test_a_slow_chrome_is_repeated_and_never_goes_back_to_the_worker(b):
    b.fake.mode("nochrome")
    i = b.ask()
    f = b.go(i)
    assert f["status"] == AWAITING and f["doc"]["state"] == "error" and f["doc"]["reason"] == "Chrome did not start" and b.fake.ran("finalize") == 2 and b.n == 1
    b.fake.mode("pass")
    b.fs.verify_again(i)
    b.go(i, DONE)
    assert b.n == 1


def test_a_missing_source_is_made_again_at_the_same_commit(b):
    i = b.ask()
    asked = b.get(i)["document"]["commit"]
    commit(b.repo, {"a.py": "later"})
    archify.shutil.rmtree(b.fs._dir(i) / "source")
    seen = []
    real = b.run._archify.run
    b.run._archify = type("A", (), {**{k: staticmethod(getattr(archify, k)) for k in ("turn", "make_tmp", "remove_tmp", "folder")}, "SERVER": archify.SERVER, "Busy": archify.Busy,
                                    "run": staticmethod(lambda home, args, **kw: (seen.append(head(Path(args[args.index("--repo-root") + 1]))), real(home, args, **kw))[1])})
    b.go(i, DONE)
    assert seen == [asked] and b.kept[0][0]["commit"] == asked


def test_a_commit_that_is_gone_is_a_server_fault(b):
    i = b.ask()
    archify.shutil.rmtree(b.fs._dir(i) / "source")
    fs = b.fs._load()
    fs[0]["document"]["commit"] = "0" * 40
    b.fs._save(fs)
    f = b.go(i)
    assert f["doc"]["state"] == "error" and f["doc"]["reason"] == diagramrun.NO_COMMIT and b.n == 1 and b.fake.ran("finalize") == 0


def test_over_120_seconds_is_a_server_fault(b):
    assert diagramrun.TIMEOUT_S == 120
    b.fake.mode("hang")
    b.run._timeout = 0.5
    i = b.ask()
    f = b.go(i)
    assert f["doc"]["state"] == "error" and "too long" in f["doc"]["reason"] and b.fake.ran("finalize") == 2 and b.n == 1
    b.idle()


def test_an_exception_is_a_server_fault_and_the_next_one_is_checked(b, capsys):
    i = b.ask()
    b.run._secret_paths = lambda names: 1 / 0
    f = b.go(i)
    assert f["doc"]["state"] == "error" and f["doc"]["reason"] == diagramrun.INTERNAL and "ZeroDivisionError" in capsys.readouterr().err
    b.run._secret_paths = chief.secret_paths
    j = b.ask("Another")
    b.go(j, DONE)


@LINUX
def test_what_a_dead_server_left_is_ended_and_checked_again(b):
    i = b.ask()
    b.fs.list()
    left = subprocess.Popen(["sleep", "60"], start_new_session=True)
    tmp = archify.make_tmp()
    got = b.fs.document_begin({"owner": 2 ** 22 + 5, "owner_start": "1", "tmp": str(tmp)})
    assert b.fs.document_note(i, got["run"], {"pid": left.pid, "pid_start": procs.process_start(left.pid)})
    b.run.recover()
    assert left.wait(10) and not tmp.exists() and b.get(i)["doc"]["state"] == "due"
    b.go(i, DONE)
    assert b.fake.ran("finalize") == 1


@LINUX
def test_a_living_owner_is_left_alone(b):
    i = b.ask()
    b.fs.list()
    other = subprocess.Popen(["sleep", "60"])
    try:
        b.fs.document_begin({"owner": other.pid, "owner_start": procs.process_start(other.pid)})
        b.run.recover()
        b.run.poke()
        until(lambda: not b.run._working)
        assert b.get(i)["doc"]["state"] == "running" and b.fake.ran("finalize") == 0
    finally:
        other.kill()
        other.wait()


def test_nothing_to_do_starts_no_thread(b):
    b.run._spawn = lambda **kw: 1 / 0
    b.run.poke()
    assert b.fake.ran("finalize") == 0


def test_a_thread_that_does_not_start_is_tried_again(b, capsys):
    i = b.ask()
    b.fs.list()
    b.run._spawn = lambda **kw: 1 / 0
    b.run.poke()
    assert not b.run._working
    b.run._spawn = threading.Thread
    b.go(i, DONE)


@pytest.mark.parametrize("times", [1, 3])
def test_a_result_that_cannot_be_written_is_a_server_fault_and_is_checked_again(b, capsys, times):
    """The disk is full when the check ends: for one write, or also for the note that it failed."""
    i = b.ask()
    b.fs.list()
    real, left = b.fs._save, [times]

    def save(fs):
        if left[0] and any((f.get("doc") or {}).get("state") not in (None, "running") for f in fs):
            left[0] -= 1
            raise OSError("no space left on device")
        real(fs)

    b.fs._save = save
    f = b.go(i, DONE)
    assert left == [0] and f["doc"]["errors"] == 1 and b.fake.ran("finalize") == 2 and b.n == 1 and "no space left" in capsys.readouterr().err
    b.idle()


def test_a_request_cancelled_while_its_result_could_not_be_written_stays_cancelled(b):
    i = b.ask()
    b.fs.list()
    real = b.fs.document_end
    b.fs.document_end = lambda *a: 1 / 0
    b.run.poke()
    until(lambda: not b.run._working)
    b.fs.document_end = real
    b.fs.cancel(i)
    b.run.poke()
    until(lambda: not b.run._working)
    assert b.get(i)["status"] == CANCELLED and b.kept == [] and b.run._unsaved is None


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need a privilege on Windows")
def test_a_link_in_place_of_the_check_folder_or_of_its_file_is_never_followed(b, tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    for name in ("diagram.html", "other"):
        (out / name).write_text("mine", encoding="utf-8")
    i = b.ask()
    (b.fs._dir(i) / "check").symlink_to(out)
    b.go(i, DONE)
    j = b.ask("Another")
    (b.fs._dir(j) / "check").mkdir()
    (b.fs._dir(j) / "check" / "diagram.html.tmp").symlink_to(out / "other")
    b.go(j, DONE)
    assert {(out / n).read_text(encoding="utf-8") for n in ("diagram.html", "other")} == {"mine"} and len(b.kept) == 2
