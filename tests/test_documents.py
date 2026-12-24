"""The documents generated from a project: where they are kept, whether they still hold, and the tickets that open them.
Real git repositories."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomicio  # noqa: E402
import documents  # noqa: E402
from test_integrate import _g  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="names that differ only in case")


def make_repo(root: Path, files: dict) -> Path:
    root.mkdir(parents=True)
    _g(root, "init", "-q", "-b", "main")
    _g(root, "config", "user.name", "T")
    _g(root, "config", "user.email", "t@example.com")
    commit(root, files)
    return root


def commit(root: Path, files: dict, msg: str = "c") -> str:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    _g(root, "add", "-A")
    _g(root, "commit", "-q", "-m", msg)
    return head(root)


def head(root: Path) -> str:
    return documents._git(root, "rev-parse", "HEAD").stdout.strip()


def record(path, lang="py", folder="", commit="c" * 40, files=("a.py",), **kw) -> dict:
    return {"id": documents.doc_id(path, "analysis", "", lang, folder), "kind": "analysis", "subject": "", "lang": lang, "folder": folder, "commit": commit,
            "branch": "main", "at": 1.0, "cost": 0, "files": list(files), "removed": [], "path": str(path), **kw}


@pytest.fixture
def store(tmp_path):
    return documents.Store(tmp_path / "state")


@pytest.fixture
def page(tmp_path):
    def make(text):
        p = tmp_path / "page.html"
        p.write_text(text, encoding="utf-8")
        return p
    return make


# ---------------------------------------------------------------- does it still hold?
def test_same_changed_and_gone_on_a_real_repo(tmp_path):
    r = make_repo(tmp_path / "r", {"a.py": "1", "b.py": "1", "other.md": "x"})
    rec = record(r, commit=head(r), files=["a.py", "b.py"])
    assert documents.freshness(r, rec) == {"state": "same", "changed": 0, "passed": 0}
    commit(r, {"other.md": "y"})
    assert documents.freshness(r, rec) == {"state": "same", "changed": 0, "passed": 1}
    commit(r, {"a.py": "2"})
    assert documents.freshness(r, rec) == {"state": "changed", "changed": 1, "passed": 2}
    (r / "b.py").write_text("not committed", encoding="utf-8")
    assert documents.freshness(r, rec)["changed"] == 1
    assert documents.freshness(r, {**rec, "commit": "0" * 40})["state"] == "gone"
    assert documents.freshness(tmp_path, rec)["state"] == "gone"            # not a repo (any more)


def test_a_renamed_cited_file_counts_as_changed(tmp_path):
    r = make_repo(tmp_path / "r", {"a.py": "the same content\n" * 20})
    rec = record(r, commit=head(r))
    _g(r, "mv", "a.py", "z.py")
    _g(r, "commit", "-q", "-m", "mv")
    assert documents.freshness(r, rec) == {"state": "changed", "changed": 1, "passed": 1}


def test_names_with_accents_and_spaces(tmp_path):
    r = make_repo(tmp_path / "r", {"ação útil.py": "1", "b.py": "1"})
    rec = record(r, commit=head(r), files=["ação útil.py"])
    commit(r, {"ação útil.py": "2"})
    assert documents.freshness(r, rec)["changed"] == 1


def test_a_new_file_only_adds_to_the_commits_passed(tmp_path):
    r = make_repo(tmp_path / "r", {"a.py": "1"})
    rec = record(r, commit=head(r))
    commit(r, {"new.py": "1"})
    assert documents.freshness(r, rec) == {"state": "same", "changed": 0, "passed": 1}


# ---------------------------------------------------------------- keeping them
def test_a_saved_document_is_read_back(store, page):
    p = "/r/repo"
    got = store.save(p, record(p), page("one"))
    assert store.get(p, got["id"])["commit"] == "c" * 40 and store.html(p, got["id"]).read_text(encoding="utf-8") == "one"
    assert [d["id"] for d in store.list(p)] == [got["id"]]


def test_a_failed_save_keeps_the_previous_document(store, page, monkeypatch):
    p = "/r/repo"
    rec = store.save(p, record(p), page("one"))

    def boom(*a, **k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(atomicio, "write_text", boom)
        with pytest.raises(OSError):
            store.save(p, record(p, commit="d" * 40), page("two"))
    assert store.get(p, rec["id"])["commit"] == "c" * 40 and store.html(p, rec["id"]).read_text(encoding="utf-8") == "one"
    assert len(list(store.folder(p).glob("*.html"))) == 1


def test_the_previous_page_is_removed_after_the_swap(store, page):
    p = "/r/repo"
    old = store.html(p, store.save(p, record(p), page("one"))["id"])
    new = store.html(p, store.save(p, record(p, commit="d" * 40), page("two"))["id"])
    assert not old.exists() and new.read_text(encoding="utf-8") == "two" and len(list(store.folder(p).glob("*.html"))) == 1


def test_an_unreadable_record_counts_as_absent(store, page):
    p = "/r/repo"
    rec = store.save(p, record(p), page("one"))
    for bad in ("{", "[]", "null"):
        (store.folder(p) / f"{rec['id']}.json").write_text(bad, encoding="utf-8")
        assert store.list(p) == [] and store.get(p, rec["id"]) is None and store.html(p, rec["id"]) is None


def test_the_key_is_the_folder_not_the_name(tmp_path):
    key = documents.folder_key(tmp_path / "Meu repo ção")
    assert key.isascii() and " " not in key and key == documents.folder_key(str(tmp_path / "x" / ".." / "Meu repo ção"))


def test_two_folders_with_one_name_do_not_mix(store, page):
    a, b = "/one/repo", "/two/repo"
    ra = store.save(a, record(a), page("a"))
    rb = store.save(b, record(b), page("b"))
    assert documents.folder_key(a) != documents.folder_key(b)
    assert store.get(a, rb["id"]) is None and store.html(b, ra["id"]) is None
    assert store.html(a, ra["id"]).read_text(encoding="utf-8") == "a"


def test_two_projects_with_the_same_language_and_folder_have_different_ids():
    one = documents.doc_id("/one/repo", "analysis", "", "py", "")
    assert one != documents.doc_id("/two/repo", "analysis", "", "py", "") and one == documents.doc_id("/one/x/../repo", "analysis", "", "py", "")
    assert len({one, documents.doc_id("/one/repo", "analysis", "", "ts", ""), documents.doc_id("/one/repo", "analysis", "", "py", "app")}) == 3


@LINUX
def test_folders_that_differ_only_in_case_do_not_mix():
    assert documents.folder_key("/one/Repo").split("-")[-1] != documents.folder_key("/one/repo").split("-")[-1]
    assert documents.doc_id("/one/Repo", "analysis", "", "py", "") != documents.doc_id("/one/repo", "analysis", "", "py", "")


def test_an_id_that_is_not_one_reads_nothing(store, page):
    p = "/r/repo"
    store.save(p, record(p), page("one"))
    (store.folder(p).parent / "x.json").write_text(json.dumps(record(p)), encoding="utf-8")
    for bad in ("../x", "", "x", "A" * 16, None):
        assert store.get(p, bad) is None and store.html(p, bad) is None


def test_runs_show_with_and_without_a_document(store, page):
    p = "/r/repo"
    rec = store.save(p, record(p), page("one"))
    store.set_run(p, rec["id"], {"state": "failed", "reason": "x", "lang": "py", "folder": "", "path": p})
    other = documents.doc_id(p, "analysis", "", "ts", "web")
    store.set_run(p, other, {"state": "running", "lang": "ts", "folder": "web", "path": p})
    rows = {r["id"]: r for r in store.list(p)}
    assert rows[rec["id"]]["commit"] and rows[rec["id"]]["run"]["state"] == "failed"
    assert "commit" not in rows[other] and (rows[other]["lang"], rows[other]["folder"], rows[other]["run"]["state"]) == ("ts", "web", "running")
    assert store.get(p, other)["run"]["state"] == "running" and store.html(p, other) is None
    assert {r["id"] for r in store.runs()} == {rec["id"], other}
    store.set_run(p, other, None)
    assert {r["id"] for r in store.list(p)} == {rec["id"]}


# ---------------------------------------------------------------- tickets
def test_a_ticket_expires_and_opens_only_its_document():
    now = [1000.0]
    t = documents.Tickets(clock=lambda: now[0])
    a, b = t.issue("/one", "a" * 16), t.issue("/two", "b" * 16)
    assert a != b and len(a) >= 40
    assert t.resolve("a" * 16, a) == "/one" and t.resolve("b" * 16, a) is None and t.resolve("a" * 16, "nope") is None and t.resolve("a" * 16, "") is None
    now[0] += 299
    assert t.resolve("a" * 16, a) == "/one"
    now[0] += 2
    assert t.resolve("a" * 16, a) is None
    t.issue("/one", "a" * 16)
    assert len(t._live) == 1                             # the expired ones are thrown away
