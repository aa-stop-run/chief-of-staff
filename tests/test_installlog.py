"""What the last install of each folder was and which commits worked (scripts/installlog.py): `state/installs.json`."""
import json
import threading
from pathlib import Path

import pytest

import atomicio
from installlog import KEEP, InstallLog

LAST = {"state": "verified", "ok": True, "commit": "c1", "started": 1.0, "at": 2.0}


class Tick:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1
        return self.t


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "installs.json"


def names(log, current="now"):
    return [(c["commit"], c["state"]) for c in log.candidates("/p", current)]


def test_the_last_install_survives_a_restart(path):
    log = InstallLog(path)
    assert log.last("/p") is None and log.problem() == ""
    log.set_last("/p", LAST)
    got = InstallLog(path).last("/p")
    assert got == LAST
    log.last("/p")["state"] = "x"                      # a copy: changing it changes nothing
    assert log.last("/p") == LAST and log.last("/other") is None


def test_without_a_file_it_only_remembers():
    log = InstallLog()
    log.set_last("/p", LAST)
    assert log.last("/p") == LAST and log.problem() == ""


def test_nothing_is_read_before_it_is_needed(path):
    log = InstallLog(path)
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    assert log.problem() == "unreadable"


def test_an_installed_mark_never_weakens_what_a_verification_said():
    log = InstallLog(clock=Tick())
    assert log.mark("/p", "a", "installed") is True and log.mark("/p", "a", "installed") is False
    log.mark("/p", "a", "verified")
    log.mark("/p", "a", "installed")
    assert names(log) == [("a", "verified")]
    log.mark("/p", "a", "failed")
    log.mark("/p", "a", "installed")
    assert names(log) == []
    assert log.mark("/p", "", "installed") is False


def test_the_order_of_the_candidates():
    log = InstallLog(clock=Tick())
    log.note_before("/p", "old")
    for commit, state in (("v1", "verified"), ("i1", "installed"), ("v2", "verified"), ("bad", "failed"), ("i2", "installed"), ("now", "verified")):
        log.mark("/p", commit, state)
    assert names(log) == [("v2", "verified"), ("v1", "verified"), ("i2", "installed"), ("i1", "installed"), ("old", "before")]
    log.mark("/p", "v1", "verified")                                  # verified again: the most recent one now
    assert names(log)[0] == ("v1", "verified")
    assert names(log, "old")[-1] == ("i1", "installed")


def test_the_commit_before_the_first_merge_is_kept_once():
    log = InstallLog(clock=Tick())
    log.note_before("/p", "")
    log.note_before("/p", "one")
    log.note_before("/p", "two")
    assert names(log) == [("one", "before")]
    other = InstallLog(clock=Tick())
    other.mark("/p", "a", "installed")
    other.note_before("/p", "late")
    assert names(other) == [("a", "installed")]


def test_a_commit_can_be_forgotten():
    log = InstallLog()
    log.mark("/p", "a", "installed")
    log.forget("/p", "a")
    log.forget("/p", "never")
    assert names(log) == []


def test_many_failures_never_push_out_the_way_back(path):
    log = InstallLog(path, clock=Tick())
    log.mark("/p", "older", "verified")
    log.mark("/p", "good", "verified")
    for i in range(12):
        log.mark("/p", f"bad{i}", "failed")
    assert names(log, "bad11") == [("good", "verified")]
    (folder,) = json.loads(path.read_text(encoding="utf-8"))["folders"].values()
    assert len(folder["commits"]) == KEEP + 1


def test_two_threads_lose_nothing(path):
    log = InstallLog(path)
    ts = [threading.Thread(target=log.mark, args=(f"/p{n}", "c", "verified")) for n in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    fresh = InstallLog(path)
    assert all(fresh.candidates(f"/p{n}", "") for n in range(8))


BAD = ['{"folders": {"/p": {"last"', "[]", "{}", '{"folders": []}', '{"folders": {"/p": 3}}', '{"folders": {"/p": {"commits": [{"commit": "a"}]}}}',
       '{"folders": {"/p": {"last": {"state": "verified"}}}}', '{"folders": {"/p": {"before": "x"}}}']


@pytest.mark.parametrize("text", BAD)
def test_a_broken_file_never_raises(path, text):
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    log = InstallLog(path)
    assert log.last("/p") is None and log.candidates("/p", "") == [] and log.problem() == "unreadable"
    assert path.read_text(encoding="utf-8") == text                     # reading changes nothing
    log.note_before("/p", "a")
    log.set_last("/p", LAST)
    assert log.problem() == "unreadable"                                # said until the Chief restarts
    assert path.with_name("installs.json.bad").read_text(encoding="utf-8") == text
    assert InstallLog(path).last("/p") == LAST and InstallLog(path).problem() == ""


def test_a_file_that_cannot_be_read_is_never_overwritten(path, monkeypatch):
    InstallLog(path).set_last("/p", LAST)
    before = path.read_bytes()

    def refuse(self, *a, **k):
        raise PermissionError("no")
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", refuse)
        log = InstallLog(path)
        assert log.problem() == "unreadable"
        log.set_last("/p", {**LAST, "state": "failed"})
    log.mark("/p", "x", "verified")
    assert log.last("/p")["state"] == "failed" and path.read_bytes() == before
    assert not path.with_name("installs.json.bad").exists()


def test_a_file_that_cannot_be_written_is_said_until_it_works(path, monkeypatch):
    log = InstallLog(path)

    def refuse(*a, **k):
        raise OSError("read-only")
    with monkeypatch.context() as m:
        m.setattr(atomicio, "write_text", refuse)
        log.set_last("/p", LAST)
        assert log.problem() == "unwritable" and log.last("/p") == LAST
    log.mark("/p", "a", "verified")
    assert log.problem() == "" and InstallLog(path).last("/p") == LAST


def test_the_default_never_replaces_an_own_verification():
    log = InstallLog(clock=Tick())
    log.mark("/p", "a", "verified")
    log.mark("/p", "b", "verified")
    log.mark("/p", "a", "verified", default=True)
    first = log.candidates("/p", "")[0]
    assert (first["commit"], first["at"], first.get("default")) == ("a", 1.0, None)       # the own mark, now the most recent used
    log.mark("/p", "a", "failed")
    assert names(log) == [("b", "verified")]
    log.mark("/p", "c", "verified", default=True)
    assert log.candidates("/p", "")[-1]["default"] is True
    log.mark("/p", "c", "verified")
    assert not log.candidates("/p", "")[0].get("default")                                 # an own one replaces a default one
    log.mark("/p", "d", "failed", default=True)
    assert "d" not in dict(names(log))


def test_the_order_with_defaults():
    log = InstallLog(clock=Tick())
    log.note_before("/p", "old")
    log.mark("/p", "own", "verified")
    log.mark("/p", "def1", "verified", default=True)
    log.mark("/p", "inst", "installed")
    log.mark("/p", "def2", "verified", default=True)
    assert [c["commit"] for c in log.candidates("/p", "")] == ["own", "def2", "def1", "inst", "old"]


def test_a_file_from_before_the_default(path):
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"folders": {str(Path("/p")): {"last": LAST, "commits": [{"commit": "a", "state": "verified", "at": 1.0},
                                                                                       {"commit": "b", "state": "installed", "at": 2.0}]}}}),
                    encoding="utf-8")
    log = InstallLog(path, clock=Tick())
    assert names(log) == [("a", "verified"), ("b", "installed")] and log.last("/p") == LAST and log.problem() == ""
