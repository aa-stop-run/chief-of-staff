"""The three commands a diagram's worker may run (`python scripts/archify.py … guide|draft|build --request <id>`): they take a request's
id and nothing else, and `build` delivers only what passed. Archify is a stand-in (tests/diagram_bench.py)."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import archify  # noqa: E402
import diagramcmd  # noqa: E402
import procs  # noqa: E402
from diagram_bench import DRAWING, Fake, write  # noqa: E402
from test_analysisrun import until  # noqa: E402
from test_documents import head, make_repo  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
pytestmark = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")
FID = "sequencia-261230101010"


class Desk:
    def __init__(self, tmp_path, monkeypatch, capsys):
        self.home, self.cap = tmp_path / "home", capsys
        self.fake = Fake(tmp_path, self.home, monkeypatch)
        self.dir = self.home / "state" / "features" / FID
        make_repo(self.dir / "source", {"a.py": "1", "app/b.py": "2"})
        self.commit = head(self.dir / "source")
        self.request()

    def request(self, **over):
        doc = {"kind": "sequence", "subject": "Login", "commit": self.commit, "branch": "main"}
        f = {"id": FID, "kind": "document", "status": "working", "lang": "pt", "document": {**doc, **over.pop("document", {})}, **over}
        write(self.home / "state" / "features.json", [f])

    def run(self, *args, fid=FID):
        rc = diagramcmd.main(["--home", str(self.home), *args, "--request", fid])
        return rc, self.cap.readouterr().out

    def drafted(self):
        assert self.run("draft")[0] == 0
        write(self.dir / "diagram.json", DRAWING)

    def json(self, name):
        p = self.dir / name
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None

    def clean(self):
        assert list(self.fake.temp.iterdir()) == []


@pytest.fixture
def d(tmp_path, monkeypatch, capsys):
    x = Desk(tmp_path, monkeypatch, capsys)
    yield x
    x.fake.close()


def test_the_guide_brings_the_type_and_the_compact_format(d):
    rc, out = d.run("guide")
    assert rc == 0 and "GUIDE FOR sequence" in out and "## Compact graphs" in out and "Write `meta.title`" in out and "not this" not in out
    d.clean()


def test_the_draft_says_where_the_evidence_is_and_starts_again(d):
    write(d.dir / "draft" / "old" / "session-0.json", {})
    rc, out = d.run("draft")
    evidence = Path(out.strip().splitlines()[-1])
    assert rc == 0 and evidence.read_text(encoding="utf-8") == "# evidence" and d.dir in evidence.parents and not (d.dir / "draft" / "old").exists()
    assert json.loads(next(d.dir.glob("draft/**/session-*.json")).read_text(encoding="utf-8"))["question"] == "Login"
    d.clean()


def test_without_a_subject_a_question_is_asked_in_the_request_language(d):
    d.request(document={"kind": "architecture", "subject": ""})
    assert d.run("draft")[0] == 0
    asked = json.loads(next(d.dir.glob("draft/**/session-*.json")).read_text(encoding="utf-8"))["question"]
    assert asked == diagramcmd.DEFAULT_QUESTION["pt"]


def test_a_pass_delivers_and_forgets_the_refusal(d):
    d.drafted()
    write(d.dir / "refusal.json", {"reason": "old"})
    rc, _ = d.run("build")
    got = d.json("candidate.json")
    assert rc == 0 and got["meta"]["repository"]["revision"] == d.commit and got["components"] == DRAWING["components"] and d.json("refusal.json") is None
    d.clean()


def test_a_refusal_keeps_the_previous_diagram_and_says_why(d):
    d.drafted()
    write(d.dir / "candidate.json", {"mine": 1})
    d.fake.mode("refuse")
    rc, out = d.run("build")
    assert rc == diagramcmd.REFUSED == 3 and "the label does not fit" in out.splitlines()[0]
    assert d.json("candidate.json") == {"mine": 1} and "the label does not fit" in d.json("refusal.json")["reason"] and d.json("refusal.json")["at"]
    assert str(d.fake.temp) not in out + json.dumps(d.json("refusal.json"))             # no temporary folder in what the page may show
    d.clean()


def test_the_servers_own_rules_are_applied_too(d):
    d.drafted()
    write(d.dir / "diagram.json", {**DRAWING, "connections": [{"citations": [{"path": "conf/.env", "line": 1}]}]})
    assert d.run("build")[0] == 3 and "conf/.env" in d.json("refusal.json")["reason"] and d.json("candidate.json") is None


def test_busy_and_a_machine_fault_are_not_refusals(d, monkeypatch):
    d.drafted()
    d.fake.mode("nochrome")
    rc, out = d.run("build")
    assert rc == diagramcmd.MACHINE == 5 and "Chrome did not start" in out
    monkeypatch.setattr(diagramcmd, "WAIT_S", 0)
    with archify.turn(d.home, 0, threading.Event()):
        rc, out = d.run("build")
    assert rc == diagramcmd.BUSY == 4 and out.strip()
    assert d.json("refusal.json") is None and d.json("candidate.json") is None
    d.clean()


def test_a_result_outside_the_temporary_folder_is_not_delivered(d):
    d.drafted()
    d.fake.mode("outside")
    assert d.run("build")[0] == 3 and "not the one delivered" in d.json("refusal.json")["reason"]


def test_building_needs_a_draft_and_a_drawing(d):
    rc, out = d.run("build")
    assert rc == 3 and "draft" in out
    d.run("draft")
    rc, out = d.run("build")
    assert rc == 3 and "diagram.json" in out and d.fake.ran("build") == 0


def test_a_draft_that_fails_says_why(d):
    d.fake.mode("baddraft")
    rc, out = d.run("draft")
    assert rc == 5 and "no origin here" in out


def test_it_only_takes_a_request_id(d):
    for bad in ("../x", "/etc", "", "UPPER", "nope-1"):
        assert d.run("guide", fid=bad)[0] == 2, bad
    for args in (["finalize", "--request", FID], ["build"], ["build", "--request", FID, "--out-dir", "/x"], ["build", "/x", "--request", FID],
                 ["guide", "--home", "/other", "--request", FID], ["guide", "--request", FID, "--request", FID]):
        with pytest.raises(SystemExit) as e:
            diagramcmd.main(["--home", str(d.home), *args])
        assert e.value.code == 2


@pytest.mark.parametrize("over", [{"status": "awaiting"}, {"status": "done"}, {"status": "cancelled"}, {"kind": "feature", "document": None},
                                  {"document": {"kind": "gantt"}}])
def test_a_closed_or_other_kind_of_request_is_refused(d, over):
    if over.get("document", 1) is None:
        write(d.home / "state" / "features.json", [{"id": FID, "kind": "feature", "status": "working"}])
    else:
        d.request(**over)
    assert d.run("guide")[0] == 2 and d.fake.ran("guide") == 0


def test_a_missing_list_of_requests_is_refused(d):
    (d.home / "state" / "features.json").write_text("{", encoding="utf-8")
    assert d.run("guide")[0] == 2 and (d.home / "state" / "features.json").read_text(encoding="utf-8") == "{"


def test_a_subject_that_is_a_path_is_never_read(d, tmp_path):
    secret = write(tmp_path / "private.txt", "MARKER-7731")
    d.request(document={"subject": str(secret)})
    _, out = d.run("draft")
    session = next(d.dir.glob("draft/**/session-*.json")).read_text(encoding="utf-8")
    assert json.loads(session)["question"] == str(secret) and "MARKER-7731" not in session + out
    assert str(secret) not in d.fake.log.read_text(encoding="utf-8")           # Archify reads a brief that is a file's path: it gets ours


def test_the_type_and_the_commit_come_from_the_request_list(d):
    write(d.dir / "pipeline.json", {"document": {"kind": "architecture", "commit": "b" * 40}})
    d.request(document={"commit": "b" * 40})
    d.drafted()
    assert d.run("build")[0] == 3 and d.json("candidate.json") is None         # the source is at another commit than the one asked for


@LINUX
def test_sigterm_leaves_no_process_no_folder_and_a_free_turn(d):
    d.drafted()
    env = {**os.environ, "FAKE_MODE": "hang", "ARCHIFY_TEST": "1"}
    code = f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r}); import archify, diagramcmd; archify.TREE_HASH = {d.fake.hash!r}; sys.exit(diagramcmd.main(sys.argv[1:]))"
    p = subprocess.Popen([sys.executable, "-c", code, "--home", str(d.home), "build", "--request", FID], env=env, stdout=subprocess.DEVNULL)
    until(lambda: list(d.fake.temp.glob("chief-ax-*/up")))
    kids = [int(x) for x in os.listdir("/proc") if x.isdigit() and (procs.proc_stat(x) or ["", "0"])[1] == str(p.pid)]
    assert kids
    p.send_signal(signal.SIGTERM)
    assert p.wait(20) == 143
    assert not any(procs.group_alive(k) for k in kids)
    d.clean()
    with archify.turn(d.home, 0, threading.Event()):
        pass


def test_the_file_the_worker_calls_is_archify_py(d):
    began = time.monotonic()
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "archify.py"), "--home", str(d.home), "guide", "--request", "nope-1"], capture_output=True, text=True)
    assert r.returncode == 2 and r.stdout.strip() and time.monotonic() - began < 20
