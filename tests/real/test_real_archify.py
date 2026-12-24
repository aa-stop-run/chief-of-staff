"""The code analysis with the REAL Archify (the audited copy), on a clone of this repo. Opt-in: no AI and no tokens, only time.

    CHIEF_ARCHIFY_DIR=<folder of the audited copy> python3 -m pytest tests/real/test_real_archify.py -q -s
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import analysisrun  # noqa: E402
import archify  # noqa: E402
import chief  # noqa: E402
import codelangs  # noqa: E402
import documents  # noqa: E402

AUDITED = os.environ.get("CHIEF_ARCHIFY_DIR", "")
pytestmark = [pytest.mark.real, pytest.mark.skipif(not AUDITED, reason="set CHIEF_ARCHIFY_DIR to the audited copy of Archify")]
MARKER = "marker-7f3a91c2"


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def left():
    return {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith(("chief-ax-", "archify-"))}


def test_the_proposed_python_folder_links_the_imports_and_a_folder_inside_the_package_warns(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "Sample"
    (repo / "back" / "app").mkdir(parents=True)
    for name, text in {"__init__": "", "a": "from app.b import f\nimport os\n", "b": "def f():\n    return 1\n", "c": "from app.b import f\n"}.items():
        (repo / "back" / "app" / f"{name}.py").write_text(text, encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "one")
    archify.install(home, AUDITED)
    store = documents.Store(home / "state")
    runs = analysisrun.Runs(home, store, chief.secret_paths)
    proposed = codelangs.propose(codelangs.tree(repo)[0])
    assert proposed == [{"lang": "py", "folder": "back", "files": 4}]
    for folder, unlinked in (("back", False), ("back/app", True)):
        doc = runs.start(str(repo), "py", folder)
        assert runs.wait(doc, analysisrun.TIMEOUT_S + 30)
        entry = store.get(str(repo), doc)
        assert "run" not in entry and entry["unlinked"] is unlinked, folder


def test_the_real_archify_analyses_this_repo(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "Chief"
    git(tmp_path, "clone", "-q", "--no-hardlinks", str(ROOT), str(repo))
    (repo / "planted").mkdir()
    (repo / "planted" / "credentials.json").write_text('{"k": "%s"}' % MARKER, encoding="utf-8")
    (repo / "planted" / ".env.py").write_text(f'KEY = "{MARKER}"\n', encoding="utf-8")
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-q", "-m", "planted")
    installed = archify.install(home, AUDITED)
    store, before = documents.Store(home / "state"), left()
    runs = analysisrun.Runs(home, store, chief.secret_paths)
    started = time.time()
    doc = runs.start(str(repo), "py", "")
    assert runs.wait(doc, analysisrun.TIMEOUT_S + 30)
    entry = store.get(str(repo), doc)
    assert "run" not in entry, entry["run"]
    page = store.html(str(repo), doc)
    text = page.read_text(encoding="utf-8")
    print(f"\n{time.time() - started:.1f} s, {page.stat().st_size / 1024:.0f} KB, {len(entry['files'])} files")
    assert page.stat().st_size > 100 * 1024 and "scripts/chief.py" in entry["files"]
    assert entry["removed"] == ["planted/.env.py", "planted/credentials.json"]
    assert str(home) not in text and str(Path(tempfile.gettempdir()) / archify.TMP_PREFIX) not in text
    assert MARKER not in text and "planted" not in text
    assert archify.tree_hash(installed) == archify.TREE_HASH          # it wrote nothing into its own folder
    assert left() <= before and not list(store.root.glob("*/work/*")) and git(repo, "status", "--porcelain") == ""
    assert len(git(repo, "worktree", "list").splitlines()) == 1
