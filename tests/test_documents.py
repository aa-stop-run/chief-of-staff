"""The documents generated from a project: where they are kept, whether they still hold, and the tickets that open them.
Real git repositories."""
import json
import os
import sys
import time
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


def test_only_the_cited_paths_and_what_is_inside_them_count():
    names = ["a.py", "app/b.py", "app/sub/c.py", "application/d.py", "x"]
    for cited, n in ((["a.py"], 1), (["app"], 2), (["app/sub"], 1), ([""], 5), (["."], 5), (["app/b.py", "app"], 2), ([], 0)):
        assert documents.count_cited(names, cited) == n, cited


def test_a_large_project_is_compared_quickly():
    names = [f"src/pkg{i % 50}/changed{i}.py" for i in range(20000)]
    began = time.monotonic()
    assert documents.count_cited(names, [f"src/pkg{i % 50}/cited{i}.py" for i in range(20000)] + [names[7]]) == 1
    assert time.monotonic() - began < 5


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

# ---------------------------------------------------------------- the diagrams
def diagram(path, subject="", kind="architecture", **kw) -> dict:
    id = documents.doc_id(path, kind, documents.subject_key(subject), "", "")
    return {"id": id, "kind": kind, "subject": subject, "lang": "pt", "folder": "", "commit": "c" * 40, "branch": "main", "at": 1.0, "cost": 0, "unpriced": False,
            "request": "r-1", "files": ["a.py"], "path": str(path), **kw}


def test_a_diagram_and_an_analysis_live_side_by_side(store, page, tmp_path):
    p = tmp_path / "Repo"
    an, seq, arch, arch2 = record(p), diagram(p, "b", "sequence"), diagram(p, "Zeta"), diagram(p, "alfa")
    for r in (an, seq, arch, arch2):
        store.save(p, r, page(r["id"]))
    assert [r["id"] for r in store.list(p)] == [arch2["id"], arch["id"], seq["id"], an["id"]]
    for r in (an, seq):
        assert store.get(p, r["id"])["kind"] == r["kind"] and store.html(p, r["id"]).read_text(encoding="utf-8") == r["id"]
    assert store.html(p, seq["id"]).parent.name == documents.DIAGRAMS_DIR == documents.folder_of("sequence") and documents.folder_of("analysis") == documents.ANALYSIS_DIR
    assert store.html(p, an["id"]).parent.name == documents.ANALYSIS_DIR


def test_the_subject_ignores_case_and_spaces_and_the_language(tmp_path):
    a, b = documents.clean_subject("  O  Login\n do Cliente "), documents.clean_subject("o login do CLIENTE")
    assert a == "O Login do Cliente" and documents.subject_key(a) == documents.subject_key(b)
    assert diagram(tmp_path, a, lang="pt")["id"] == diagram(tmp_path, b, lang="en")["id"] != diagram(tmp_path, a, "sequence")["id"]
    assert documents.clean_subject(None) == "" and len(documents.clean_subject("x" * 120)) == 120
    for bad in ("x" * 121, 3, ["a"]):
        with pytest.raises(ValueError):
            documents.clean_subject(bad)


def test_a_changed_file_inside_a_cited_folder_counts(tmp_path):
    r = make_repo(tmp_path / "r", {"app/x/a.py": "1", "apple.py": "1", "b.py": "1"})
    base = head(r)
    commit(r, {"app/x/a.py": "2", "app/x/c.py": "2", "apple.py": "2"})
    changed = lambda *files: documents.freshness(r, {"commit": base, "files": list(files)})["changed"]  # noqa: E731
    assert changed("app") == 2 and changed("app/") == 2 and changed("app/x", "b.py") == 2 and changed("b.py") == 0 and changed(".") == 3 and changed("app", "apple.py") == 3


def test_removing_erases_the_record_and_its_pages(store, page, tmp_path):
    p = tmp_path / "Repo"
    gone, kept, only_run = diagram(p, "a"), diagram(p, "b"), record(p)
    for r in (gone, kept):
        store.save(p, r, page("x"))
    store.set_run(p, only_run["id"], {"state": "failed", "lang": "py", "folder": "", "path": str(p)})
    assert store.remove(p, gone["id"]) and store.remove(p, only_run["id"])
    assert [r["id"] for r in store.list(p)] == [kept["id"]] and store.html(p, kept["id"])
    assert not [f for f in store.root.rglob("*") if f.is_file() and kept["id"] not in f.name]
    assert store.remove(p, gone["id"]) is False and store.remove(p, "../" + kept["id"]) is False


def test_the_source_is_the_asked_commit_without_secrets_or_links(tmp_path):
    import chief
    r = make_repo(tmp_path / "r", {"a.py": "1", "conf/credentials.json": "KEY", ".env": "KEY", ".env.example": "x"})
    if os.name != "nt":
        (r / "out").symlink_to(tmp_path)
    asked = commit(r, {"a.py": "2"})
    commit(r, {"a.py": "3"})
    dest = tmp_path / "f" / "source"
    documents.make_source(r, asked, dest, chief.secret_paths)
    assert (dest / "a.py").read_text(encoding="utf-8") == "2" and head(dest) == asked and (dest / ".env.example").is_file()
    assert not (dest / ".env").exists() and not (dest / "conf" / "credentials.json").exists() and not os.path.lexists(dest / "out")
    assert (r / ".env").is_file() and (r / "a.py").read_text(encoding="utf-8") == "3"
    documents.shutil.rmtree(dest)                                                     # deleted by hand: git still lists it, and it is made again
    documents.make_source(r, asked, dest, chief.secret_paths)
    documents.make_source(r, asked, dest, chief.secret_paths)
    assert head(dest) == asked
    with pytest.raises(documents.CombineError):
        documents.make_source(r, "0" * 40, tmp_path / "f" / "other", chief.secret_paths)


def test_the_last_known_cost_survives_the_ledger(store, page, tmp_path):
    p, q = tmp_path / "Repo", tmp_path / "Other"
    a, b = diagram(p, "a", request="r-a"), diagram(q, "b", request="r-b")
    store.save(p, a, page("x"))
    store.save(q, b, page("x"))
    html = store.html(p, a["id"])
    store.note_costs({"r-a": {"cost_usd": 1.5, "unpriced": True}, "r-z": {"cost_usd": 9}})
    assert (store.get(p, a["id"])["cost"], store.get(p, a["id"])["unpriced"], store.get(q, b["id"])["cost"]) == (1.5, True, 0)
    store.note_costs({"r-a": {"cost_usd": 0.0, "unpriced": False}})
    store.note_costs({})
    assert store.get(p, a["id"])["cost"] == 1.5 and store.html(p, a["id"]) == html


def test_a_ticket_may_carry_its_own_file(tmp_path):
    now = [1.0]
    t = documents.Tickets(clock=lambda: now[0])
    own, plain = t.issue("/one", "a" * 16, tmp_path / "new.html"), t.issue("/one", "a" * 16)
    assert t.lookup("a" * 16, own) == ("/one", tmp_path / "new.html") and t.lookup("a" * 16, plain) == ("/one", None)
    assert t.lookup("b" * 16, own) is None and t.resolve("a" * 16, own) == "/one"
    now[0] += 301
    assert t.lookup("a" * 16, own) is None
