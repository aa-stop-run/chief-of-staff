"""Fix until clean: a review that passes «with reservations» (or approved) but still lists findings at or above the configured
severity sends them back to the implementer by itself, and the review runs again, up to a number of rounds. Only a clean review
(or the last round) is committed and handed to the user."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
from features import Features  # noqa: E402
from test_auto_review import REVIEW_OK, REVIEW_RESERVES, TESTS_OK, Fake, FakeCommit, feature_in_build, finish_stage  # noqa: E402

REVIEW_MEDIUM = ("## Verdict\nWITH RESERVATIONS — two things to tidy.\n\n## Findings\n"
                 "- **[MEDIUM] a.py:3 — no timeout:** add one\n- **[LOW] a.py:1 — name:** rename\n" + TESTS_OK)
REVIEW_APPROVED_HIGH = ("## Verdict\nAPPROVED — works.\n\n## Findings\n- **[HIGH] b.py:9 — leaks a handle:** close it\n" + TESTS_OK)


def world(tmp_path, polish=("MEDIUM", 2)):
    fake, commit = Fake(), FakeCommit()
    fs = Features(tmp_path, fake.launch, fake.is_active, auto_review=True, committer=commit, polish=lambda: polish)
    return fs, fake, commit


def in_review(fs, fake, root):
    f = feature_in_build(fs, fake, root)
    finish_stage(fs, fake, root, f["id"], "report.md")
    return f


def test_findings_at_the_severity_go_back_instead_of_to_the_user(tmp_path):
    fs, fake, commit = world(tmp_path)
    f = in_review(fs, fake, tmp_path)
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_MEDIUM)
    assert (g["stage"], g["status"]) == ("build", "working") and commit.calls == []
    task = " ".join(fake.calls[-1]["task"].split())
    assert "review.md" in task and "MEDIUM" in task
    assert any(h["event"] == "fixing until clean" for h in g["history"])


def test_an_approved_review_with_a_serious_finding_also_goes_back(tmp_path):
    fs, fake, commit = world(tmp_path)
    f = in_review(fs, fake, tmp_path)
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_APPROVED_HIGH)
    assert g["stage"] == "build" and commit.calls == []


def test_then_the_review_runs_again_and_a_clean_one_is_committed(tmp_path):
    fs, fake, commit = world(tmp_path)
    f = in_review(fs, fake, tmp_path)
    finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_MEDIUM)
    g = finish_stage(fs, fake, tmp_path, f["id"], "report.md", "# fixed")
    assert (g["stage"], g["status"]) == ("review", "working")
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_OK)
    assert g["status"] == "awaiting" and len(commit.calls) == 1


def test_only_minor_findings_do_not_go_back(tmp_path):
    fs, fake, commit = world(tmp_path)
    f = in_review(fs, fake, tmp_path)
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_RESERVES)       # LOW only
    assert g["status"] == "awaiting" and len(commit.calls) == 1


def test_after_the_rounds_it_commits_and_the_user_decides(tmp_path):
    fs, fake, commit = world(tmp_path, ("MEDIUM", 2))
    f = in_review(fs, fake, tmp_path)
    for _ in range(2):
        finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_MEDIUM)
        finish_stage(fs, fake, tmp_path, f["id"], "report.md", "# fixed")
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", REVIEW_MEDIUM)
    assert g["status"] == "awaiting" and len(commit.calls) == 1
    assert sum(1 for h in g["history"] if h["event"] == "fixing until clean") == 2
    assert any(h["event"] == "still not clean" for h in g["history"])


def test_off_keeps_the_old_behaviour(tmp_path):
    for polish in (None, ("", 3), ("MEDIUM", 0)):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        fs, fake, commit = world(root, polish)
        f = in_review(fs, fake, root)
        g = finish_stage(fs, fake, root, f["id"], "review.md", REVIEW_MEDIUM)
        assert g["status"] == "awaiting" and len(commit.calls) == 1


@pytest.mark.parametrize("cfg,want", [(None, ("MEDIUM", 3)), ({"severity": "high", "max_rounds": 5}, ("HIGH", 5)),
                                      ({"severity": "off"}, None), ({"severity": "LOW", "max_rounds": 0}, None),
                                      ({"severity": "bogus"}, ("MEDIUM", 3)), ({"max_rounds": 99}, ("MEDIUM", 10)), ("x", ("MEDIUM", 3))])
def test_the_setting(monkeypatch, cfg, want):
    if cfg is None:
        monkeypatch.delitem(chief.CFG, "review_until_clean", raising=False)
    else:
        monkeypatch.setitem(chief.CFG, "review_until_clean", cfg)
    assert chief.review_polish() == want
