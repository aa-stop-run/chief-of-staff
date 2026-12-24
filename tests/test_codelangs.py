"""Which code analyses a repo is offered: its languages and, for each, the folder that holds them."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import codelangs  # noqa: E402
from test_documents import commit, make_repo  # noqa: E402
from test_integrate import _g  # noqa: E402


def test_a_python_and_typescript_repo_gets_two_proposals(tmp_path):
    r = make_repo(tmp_path / "r", {"main.py": "", "app/ação.py": "", "frontend/src/a.ts": "", "frontend/src/b.tsx": "", "frontend/vite.config.js": "", "README.md": "",
                                   "frontend/node_modules/x/i.js": "", ".venv/lib/z.py": ""})
    files, folders = codelangs.tree(r)
    assert codelangs.propose(files) == [{"lang": "ts", "folder": "frontend", "files": 3}, {"lang": "py", "folder": "", "files": 2}]
    assert {"app", "frontend", "frontend/src"} <= folders and "app/ação.py" in files


def test_ten_per_cent_is_enough_and_nine_is_not():
    java = [f"src/{i}.java" for i in range(90)]
    assert [p["lang"] for p in codelangs.propose(java + [f"t/{i}.py" for i in range(10)])] == ["java", "py"]
    assert [p["lang"] for p in codelangs.propose(java + [f"t/{i}.py" for i in range(8)])] == ["java"]


def test_js_and_ts_count_together():
    files = [f"{i}.py" for i in range(17)] + ["web/a.js", "web/x/b.ts"]
    assert {"lang": "ts", "folder": "web", "files": 2} in codelangs.propose(files)


@pytest.mark.parametrize("files,folder", [
    (["back/app/__init__.py", "back/app/a.py", "back/app/b.py"], "back"),
    (["back/app/__init__.py", "back/app/core/__init__.py", "back/app/core/a.py"], "back"),
    (["app/__init__.py", "app/a.py"], ""),
    (["__init__.py", "a.py"], ""),
    (["back/tools/a.py", "back/tools/b.py"], "back/tools"),
    (["back/app/x/__init__.py", "back/app/y/__init__.py"], "back/app")])
def test_the_folder_proposed_for_python_is_never_inside_a_package(files, folder):
    """`from app.b import …` is only found from the folder that holds `app`."""
    assert codelangs.propose(files) == [{"lang": "py", "folder": folder, "files": len(files)}]


def test_an_init_file_only_matters_to_python():
    assert {"lang": "ts", "folder": "web", "files": 2} in codelangs.propose(["web/__init__.py", "web/a.ts", "web/b.ts"])


def test_a_dart_repo_gets_none():
    files = [f"lib/{i}.dart" for i in range(50)]
    assert codelangs.propose(files) == [] and codelangs.supported(files) is False
    assert codelangs.propose([*files, "tool/x.py"]) == [] and codelangs.supported([*files, "tool/x.py"]) is True


def test_a_repo_without_commits(tmp_path):
    (tmp_path / "r").mkdir()
    _g(tmp_path / "r", "init", "-q")
    assert codelangs.tree(tmp_path / "r") == ([], set()) and codelangs.tree(tmp_path) == ([], set())
    assert codelangs.propose([]) == []


@pytest.mark.parametrize("folder", ["..", "/etc", "a/../b", "link", "a/", "./a", "gone", None, 3])
def test_folders_outside_the_commit_are_refused(tmp_path, folder):
    r = make_repo(tmp_path / "r", {"a/x.py": "", "b/y.py": ""})
    if sys.platform != "win32":
        (r / "link").symlink_to("/etc")
        commit(r, {})
    _, folders = codelangs.tree(r)
    assert codelangs.check("py", folder, folders)
    assert codelangs.check("py", "a", folders) == "" and codelangs.check("py", "", folders) == ""
    assert codelangs.check("cobol", "a", folders) and codelangs.check(None, "a", folders) and codelangs.check(["py"], "a", folders)


def test_tracked_links_are_not_files_of_the_repo(tmp_path):
    if sys.platform == "win32":
        pytest.skip("symbolic links")
    r = make_repo(tmp_path / "r", {"a.py": ""})
    (r / "x.py").symlink_to("/etc/passwd")
    commit(r, {})
    assert codelangs.tree(r)[0] == ["a.py"]
