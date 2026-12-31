"""The diagrams with the REAL Archify and the real Chrome. Opt-in. These tests use no AI; the ones that launch workers are in
test_real_diagram_worker.py.

    CHIEF_ARCHIFY_DIR=<folder of the audited copy> python3 -m pytest tests/real/test_real_diagrams.py -q -s
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import archify  # noqa: E402
import chief  # noqa: E402
import diagramcheck  # noqa: E402
import diagramcmd  # noqa: E402
import diagramrun  # noqa: E402
import documents  # noqa: E402
from features import Features  # noqa: E402

AUDITED = os.environ.get("CHIEF_ARCHIFY_DIR", "")
pytestmark = [pytest.mark.real, pytest.mark.skipif(not AUDITED, reason="set CHIEF_ARCHIFY_DIR to the audited copy of Archify")]


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def small_repo(root: Path, origin="https://example.com/x/y.git") -> Path:
    for rel, text in {"web.py": "from store import save\n\ndef post(x):\n    return save(x)\n", "store.py": "def save(x):\n    return x\n", "config/credentials.json": "{}"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    if os.name != "nt":
        (root / "out").symlink_to(root.parent)
    git(root, "init", "-q", "-b", "main")
    git(root, "remote", "add", "origin", origin)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")
    return root


DRAWING = {"meta": {"title": "Small", "locale": "en"},
           "components": [{"id": "web", "label": "Web", "type": "backend", "sources": ["web.py:3-4"]}, {"id": "store", "label": "Store", "type": "database", "sources": ["store.py:1-2"]}],
           "connections": [{"from": "web", "to": "store", "label": "save", "citations": ["web.py:4"]}]}


def test_a_source_with_files_taken_out_is_accepted(tmp_path):
    home, repo = tmp_path / "home", small_repo(tmp_path / "Repo")
    archify.install(home, AUDITED)
    commit, source = git(repo, "rev-parse", "HEAD"), tmp_path / "f" / "source"
    documents.make_source(repo, commit, source, chief.secret_paths)
    assert not (source / "config" / "credentials.json").exists()
    tmp = archify.make_tmp()
    try:
        (tmp / "brief.md").write_text("How is it saved?", encoding="utf-8")
        (tmp / "d.json").write_text(json.dumps(DRAWING), encoding="utf-8")

        def go(*args):
            return archify.run(home, list(args), cwd=tmp, tmp=tmp, timeout=120, stop=threading.Event(), on_start=lambda pid: None, allowed=archify.WORKER)

        drafted = go("draft", "architecture", "--repo-root", str(source), "--brief", str(tmp / "brief.md"), "--out-dir", str(tmp / "draft"), "--json")
        session = archify.last_json(drafted["output"])["session"]
        built = go("build", "--session", session, "--patch", str(tmp / "d.json"), "--out-dir", str(tmp / "out"), "--json")
        raw = Path(archify.last_json(built["output"])["specification"]["path"]).read_bytes()
        got = diagramcheck.judge(built, raw, commit, chief.secret_paths)
        assert got == diagramcheck.Verdict(diagramcheck.PASSED, "", ("web.py", "store.py")), built["output"][-3000:]
    finally:
        archify.remove_tmp(tmp)


SEQUENCE = {"meta": {"title": "Save", "locale": "en"},
            "participants": [{"id": "web", "type": "backend", "label": "Web", "sources": ["web.py:3-4"]}, {"id": "store", "type": "database", "label": "Store", "sources": ["store.py:1-2"]}],
            "messages": [{"from": "web", "to": "store", "label": "save(x)", "variant": "emphasis", "citations": ["web.py:4"]},
                         {"from": "store", "to": "web", "label": "x", "variant": "return", "citations": ["store.py:2"]}]}


@pytest.mark.parametrize("kind,subject,drawing", [("architecture", "", DRAWING), ("sequence", "How is it saved?", SEQUENCE)])
def test_each_type_goes_from_the_commands_to_the_project(tmp_path, kind, subject, drawing, capsys):
    """What a worker does (its three commands) and what the server does after it, with the worker's hands played by the test."""
    home, repo, kept = tmp_path / "home", small_repo(tmp_path / "Repo", "https://someone:hunter2@example.com/x/y.git"), documents.Store(tmp_path / "home" / "state")
    archify.install(home, AUDITED)
    live = {"w1"}
    fs = Features(home / "state", lambda *a, **k: {"id": "w1", "name": "w"}, lambda i: i in live, auto_review=True, has_vault=False, on_release=live.discard,
                  keep_document=lambda f, html, rec: kept.save(f["path"], rec, html), make_source=lambda p, c, d: documents.make_source(p, c, d, chief.secret_paths))
    fid = fs.create_document("Repo", str(repo), kind, subject, "en", git(repo, "rev-parse", "HEAD"), "main")["id"]
    folder = home / "state" / "features" / fid

    def cmd(name):
        code = diagramcmd.main(["--home", str(home), name, "--request", fid])
        return code, capsys.readouterr().out

    code, guide = cmd("guide")
    assert code == 0 and "Compact graphs" in guide
    code, evidence = cmd("draft")
    assert code == 0 and Path(evidence.strip()).is_file()
    (folder / "diagram.json").write_text(json.dumps(drawing), encoding="utf-8")
    code, said = cmd("build")
    assert code == 0 and (folder / "candidate.json").is_file(), said
    (folder / "questions.json").write_text("[]", encoding="utf-8")
    live.clear()
    assert fs.verifying(fs.list()[0])
    diagramrun.Verifier(home, lambda: fs, chief.secret_paths, spawn=lambda target, daemon: type("Now", (), {"start": staticmethod(target)})).poke()
    f = fs.list()[0]
    assert f["status"] == "done" and f["doc"]["state"] == "passed", f["doc"]
    rec = kept.list(str(repo))[0]
    page = kept.html(str(repo), rec["id"]).read_text(encoding="utf-8")
    assert rec["files"] == ["web.py", "store.py"] and str(tmp_path) not in page and "chief-ax-" not in page
    assert not [p for p in folder.rglob("*") if p.is_file() and b"hunter2" in p.read_bytes() and "source" not in p.parts] and "hunter2" not in page         # the password of the origin
