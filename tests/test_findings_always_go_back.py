"""Every phase with an independent check (concept, plan, code review, analysis) sends CRITICAL, HIGH and MEDIUM findings back to its
worker by itself, whatever verdict the checker wrote; LOW ones only inform. A verdict never reads «approved» over such findings."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from features import Features  # noqa: E402
from gates import parse_review  # noqa: E402
from test_auto_review import TESTS_OK, Fake, FakeCommit, feature_in_build, finish_stage  # noqa: E402
from test_questions_js import run  # noqa: E402


def check(verdict, *severities):
    return f"## Verdict\n{verdict} — x.\n\n## Findings\n" + "".join(f"- **[{s}] a — b:** c\n" for s in severities)


SUBS = {"plan": ("fix", "plan.md", "plan-review.md", "plan fixes", "plan fixes limit"),
        "concept": ("feature", "concept.md", "concept-review.md", "concept fixes", "concept fixes limit")}


def world(tmp_path, polish=("MEDIUM", 3)):
    fake = Fake()
    return Features(tmp_path, fake.launch, fake.is_active, auto_review=True, committer=FakeCommit(), polish=lambda: polish), fake


def at_check(fs, fake, root, phase, **kw):
    f = fs.create("Alfa", "Login", "x", None, kind=SUBS[phase][0], **kw)
    if phase == "plan":
        finish_stage(fs, fake, root, f["id"], "spec.md")
        if not kw.get("autopilot"):
            fs.approve(f["id"])
    finish_stage(fs, fake, root, f["id"], SUBS[phase][1], "# v1")
    return f["id"]


@pytest.mark.with_concept
@pytest.mark.parametrize("phase", ["plan", "concept"])
@pytest.mark.parametrize("verdict,sev", [("APPROVED", "HIGH"), ("APROVADO, COM RESERVAS", "HIGH"), ("WITH RESERVATIONS", "MEDIUM"),
                                         ("BLOCKED", "MEDIUM"), ("BLOCKED", "CRITICAL")])
def test_serious_findings_go_back_whatever_the_verdict(tmp_path, phase, verdict, sev):
    fs, fake = world(tmp_path)
    fid = at_check(fs, fake, tmp_path, phase)
    _, _, review, event, _ = SUBS[phase]
    g = finish_stage(fs, fake, tmp_path, fid, review, check(verdict, sev))
    assert (g["stage"], g["status"]) == (phase, "working") and any(h["event"] == event for h in g["history"])
    task = " ".join(fake.calls[-1]["task"].split())
    assert review in task and "CRITICAL, HIGH, MEDIUM" in task and "Fix every one" in task


@pytest.mark.with_concept
@pytest.mark.parametrize("phase", ["plan", "concept"])
def test_low_findings_only_inform(tmp_path, phase):
    fs, fake = world(tmp_path)
    fid = at_check(fs, fake, tmp_path, phase)
    assert finish_stage(fs, fake, tmp_path, fid, SUBS[phase][2], check("BLOCKED", "LOW"))["status"] == "awaiting"


@pytest.mark.with_concept
@pytest.mark.parametrize("phase", ["plan", "concept"])
def test_it_stops_after_the_rounds_and_your_changes_start_them_again(tmp_path, phase):
    fs, fake = world(tmp_path, ("MEDIUM", 2))
    fid = at_check(fs, fake, tmp_path, phase)
    _, art, review, _, limit = SUBS[phase]
    for _ in range(2):
        assert finish_stage(fs, fake, tmp_path, fid, review, check("APPROVED", "MEDIUM"))["status"] == "working"
        finish_stage(fs, fake, tmp_path, fid, art, "# again")
    g = finish_stage(fs, fake, tmp_path, fid, review, check("APPROVED", "MEDIUM"))
    assert g["status"] == "awaiting" and g["history"][-1]["event"] == limit
    fs.revise(fid, "do it differently")
    finish_stage(fs, fake, tmp_path, fid, art, "# mine")
    assert finish_stage(fs, fake, tmp_path, fid, review, check("APPROVED", "MEDIUM"))["status"] == "working"


def test_autopilot_does_not_approve_a_plan_with_findings_left(tmp_path):
    fs, fake = world(tmp_path, ("MEDIUM", 1))
    f = fs.create("Alfa", "Login", "x", None, kind="maintenance", autopilot=True)
    d = tmp_path / "features" / f["id"]
    for _ in range(2):
        (d / "questions.json").write_text("[]", encoding="utf-8")
        finish_stage(fs, fake, tmp_path, f["id"], "plan.md", "# plan")
        g = finish_stage(fs, fake, tmp_path, f["id"], "plan-review.md", check("APPROVED", "HIGH"))
    assert (g["stage"], g["status"]) == ("plan", "awaiting") and g["history"][-1]["event"] == "autopilot stopped"


def test_fixes_you_ask_for_start_the_review_rounds_again(tmp_path):
    fs, fake = world(tmp_path, ("MEDIUM", 1))
    f = feature_in_build(fs, fake, tmp_path)
    bad = check("WITH RESERVATIONS", "MEDIUM") + TESTS_OK
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    finish_stage(fs, fake, tmp_path, f["id"], "review.md", bad)
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    assert finish_stage(fs, fake, tmp_path, f["id"], "review.md", bad)["status"] == "awaiting"
    fs.request_fixes(f["id"], "try again")
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    assert finish_stage(fs, fake, tmp_path, f["id"], "review.md", bad)["stage"] == "build"


VERDICTS = [("APPROVED, WITH RESERVATIONS", (), "reserves"), ("APROVADO COM RESERVAS", (), "reserves"), ("APROVADO, COM RESERVAS", ("LOW",), "reserves"),
            ("APPROVED", ("HIGH",), "reserves"), ("APROVADO", ("MEDIUM",), "reserves"), ("APPROVED", ("LOW",), "approved"),
            ("APPROVED", (), "approved"), ("BLOCKED", ("HIGH",), "blocked")]


@pytest.mark.parametrize("text,sev,want", VERDICTS)
def test_the_server_never_reads_approved_over_serious_findings(text, sev, want):
    assert parse_review(check(text, *sev))[0] == want


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_reads_the_same_verdicts():
    got = run(f"console.log(JSON.stringify({json.dumps([check(t, *s) for t, s, _ in VERDICTS])}.map(t=>parseReview(t).verdict)))")
    assert got == [w for _, _, w in VERDICTS]


@pytest.mark.parametrize("tests", ["DIVERGENT", "NOT RUN"])
def test_serious_findings_go_back_even_when_the_tests_were_not_confirmed(tmp_path, tests):
    fs, fake = world(tmp_path, ("MEDIUM", 1))
    f = feature_in_build(fs, fake, tmp_path)
    bad = check("WITH RESERVATIONS", "HIGH") + f"\n## Tests\n{tests}\nREVIEWER RESULT: 1 passed, 2 failed\n"
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    assert finish_stage(fs, fake, tmp_path, f["id"], "review.md", bad)["stage"] == "build"
    finish_stage(fs, fake, tmp_path, f["id"], "report.md")
    g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", bad)                  # the rounds are used: nothing is committed
    assert (g["stage"], g["status"]) == ("review", "awaiting") and not any(h["event"] == "committed" for h in g["history"])


def test_the_review_has_one_limit_whatever_the_verdicts(tmp_path):
    fs, fake = world(tmp_path, ("MEDIUM", 3))
    f = feature_in_build(fs, fake, tmp_path)
    back = 0
    for i in range(8):
        finish_stage(fs, fake, tmp_path, f["id"], "report.md")
        g = finish_stage(fs, fake, tmp_path, f["id"], "review.md", check(("BLOCKED", "WITH RESERVATIONS")[i % 2], "HIGH") + TESTS_OK)
        if g["status"] == "awaiting":
            break
        back += 1
    assert back == 3 and g["auto"]["fixes"] == 3
