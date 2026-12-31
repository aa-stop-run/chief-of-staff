"""The rules a diagram must meet before it is kept: the same for the worker's command and for the server. No processes, no Chrome."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402
import diagramcheck as dc  # noqa: E402

COMMIT = "a" * 40


def drawing(commit=COMMIT, **meta) -> dict:
    return {"meta": {"title": "T", "repository": {"url": "https://github.com/x/y", "revision": commit}, **meta},
            "components": [{"id": "a", "label": "A", "sources": [{"path": "a.py", "line": 1, "end_line": 2}]},
                           {"id": "b", "label": "B", "sources": [{"path": "dir/b.py", "line": 1}]}],
            "connections": [{"from": "a", "to": "b", "citations": [{"path": "a.py", "line": 3}]}]}


def run(candidate: bytes, rc=0, why="", **over) -> dict:
    said = {"ok": True, "status": "pass", "gates": dict.fromkeys(dc.GATES, "pass"),
            "repositoryReferences": {"status": "verified", "revision": COMMIT, "count": 3},
            "specification": {"path": "/x/candidate.json", "sha256": hashlib.sha256(candidate).hexdigest()}, "diagnostics": [], **over}
    return {"rc": rc, "why": why, "output": "noise\n" + json.dumps(said) + "\n"}


def judge(d=None, **over):
    raw = json.dumps(d or drawing()).encode()
    return dc.judge(run(raw, **over), raw, COMMIT, chief.secret_paths)


def failed(*codes, severity="error"):
    return judge(rc=1, ok=False, status="error", diagnostics=[{"code": c, "severity": severity, "message": f"because {c}"} for c in codes])


def test_four_passes_and_verified_citations_pass():
    got = judge()
    assert got.state == dc.PASSED and got.reason == "" and got.files == ("a.py", "dir/b.py")


@pytest.mark.parametrize("gate", dc.GATES)
@pytest.mark.parametrize("said", ["fail", "skipped", None])
def test_each_missing_gate_is_refused(gate, said):
    gates = {**dict.fromkeys(dc.GATES, "pass"), gate: said}
    got = judge(gates={k: v for k, v in gates.items() if v})
    assert got.state == dc.REFUSED and gate in got.reason


@pytest.mark.parametrize("refs", [{"status": "unverified", "revision": COMMIT}, {"status": "verified", "revision": "b" * 40}, None, "verified"])
def test_unverified_citations_or_another_commit_are_refused(refs):
    assert judge(repositoryReferences=refs).state == dc.REFUSED


def test_a_second_commit_is_refused():
    d = drawing()
    d["meta"]["repository"]["base_revision"] = "b" * 40
    assert judge(d).state == dc.REFUSED
    assert judge(drawing(commit="b" * 40)).state == dc.REFUSED              # it says another commit than the one asked for


@pytest.mark.parametrize("brand,ok", [("github", True), ("https://x.test/logo.svg", False), ("HTTP://x.test/l.png", False), ("//x.test/l.png", False),
                                      ({"url": "https://x.test/logo.svg", "sha256": "0" * 64}, False)])
def test_a_logo_by_url_is_refused(brand, ok):
    d = drawing()
    d["components"][0]["brand"] = brand
    assert (judge(d).state == dc.PASSED) is ok


def test_a_cited_secret_name_is_refused():
    d = drawing()
    d["connections"][0]["citations"].append({"path": "config/credentials.json", "line": 1})
    got = judge(d)
    assert got.state == dc.REFUSED and "config/credentials.json" in got.reason
    d["connections"][0]["citations"][-1] = {"path": ".env.example", "line": 1}
    assert judge(d).state == dc.PASSED


def test_another_file_than_the_one_tested_is_refused():
    assert judge(specification={"sha256": "0" * 64}).state == dc.REFUSED


@pytest.mark.parametrize("got", [{"rc": -15, "why": "timeout", "output": ""}, {"rc": 1, "why": "", "output": "Error: boom"},
                                 {"rc": 2, "why": "", "output": '{"ok": false, "status": "skipped", "diagnostics": [{"code": "viewer/chrome-unavailable", "message": "x"}]}'}])
def test_no_chrome_a_timeout_and_no_json_are_the_machines_fault(got):
    assert dc.judge(got, b"{}", COMMIT, chief.secret_paths).state == dc.MACHINE


@pytest.mark.parametrize("code", [*sorted(dc.MACHINE_CODES), "finalize/runtime", "finalize/stage-failure", "finalize/candidate-changed", "finalize/receipt-publication",
                                  "delivery/lock-acquire"])
def test_each_machine_code_is_not_a_refusal(code):
    assert failed(code).state == dc.MACHINE


@pytest.mark.parametrize("code", ["viewer/chrome-legend-clearance", "viewer/chrome-stage-clearance", "finalize/showcase-warnings", "viewer/viewport-overflow", "never/seen"])
def test_the_viewer_frame_and_showcase_codes_are_refusals(code):
    assert failed(code) == dc.Verdict(dc.REFUSED, f"because {code}")


def test_a_refusal_wins_over_a_cleanup_failure():
    assert failed("viewer/evidence-cleanup-incomplete", "viewer/viewport-overflow") == dc.Verdict(dc.REFUSED, "because viewer/viewport-overflow")


def test_a_failure_without_diagnostics_is_the_machines_fault():
    assert failed().state == dc.MACHINE and failed("viewer/viewport-overflow", severity="warning").state == dc.MACHINE


def test_a_bad_schema_is_a_refusal_with_its_first_message():
    assert failed("schema/required", "schema/type").reason == "because schema/required"


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"meta": []}'])
def test_a_drawing_that_is_not_one_is_refused(raw):
    assert dc.judge(run(raw), raw, COMMIT, chief.secret_paths).state == dc.REFUSED


@pytest.mark.parametrize("url,ok", [("https://github.com/x/y.git", True), ("http://h/x", True), ("ssh://git@host/x/y", True), ("git@host:x/y.git", True),
                                    ("/srv/git/x", False), ("../x", False), ("file:///x", False), ("", False), ("https://", False), ("ssh://me@host/x", False), ("https://h/a b", False),
                                    ("https://user:pw@h/x", True), ("C:/x/y", False)])
def test_which_origins_archify_accepts(url, ok):
    assert dc.origin_ok(url) is ok
