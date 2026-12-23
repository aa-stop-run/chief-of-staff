"""The numbers and the failing tests read from a suite's output (pytest and vitest)."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import testnumbers  # noqa: E402


def read(tmp_path, text):
    p = tmp_path / "junction.log"
    p.write_text(text, encoding="utf-8")
    return testnumbers.read(p)


def test_fifteen_pytest_summaries_and_one_vitest_are_added(tmp_path):
    lines = [f"======= {n} passed, 1 skipped in 3.10s =======" for n in [90] * 13 + [100]]
    lines.append("===== 125 passed, 2 warnings in 75.32s (0:01:15) =====")                    # 13*90 + 100 + 125 = 1395
    lines += ["\x1b[2m Test Files \x1b[22m \x1b[32m40 passed\x1b[39m (40)", "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m289 passed\x1b[39m\x1b[22m (289)"]
    got = read(tmp_path, "\n".join(lines))
    assert got["numbers"] == {"passed": 1684, "failed": 0, "errors": 0, "skipped": 14}
    assert got["failures"] == [] and got["more"] == 0


def test_every_kind_of_summary_line_is_read(tmp_path):
    got = read(tmp_path, "2 failed, 10 passed, 1 error in 90000.00s (1 day, 1:00:00)\n Tests  1 failed | 4 passed | 2 skipped (7)\n"
                         "3 passed, 4 subtests passed in 0.10s\n1 passed in 3s but no\n")
    assert got["numbers"] == {"passed": 17, "failed": 3, "errors": 1, "skipped": 2}         # subtests are not tests


def test_names_with_spaces_stay_whole(tmp_path):
    got = read(tmp_path, "FAILED a.py::t[x y] - assert 0\nFAILED a.py::t[x z]\nFAILED a.py::t[a - b] - boom\n FAIL  src/a.test.ts > cart > adds up\n")
    assert got["failures"] == ["a.py::t[x y]", "a.py::t[x z]", "a.py::t[a - b]", "src/a.test.ts > cart > adds up"]


def test_each_failure_is_listed_once_and_capped(tmp_path):
    names = [f"tests/test_a.py::test_{i}" for i in range(25)]
    text = "\n".join([f"{n} FAILED   [ 1%]" for n in names] + [f"FAILED {n} - assert 1 == 2" for n in names] * 2
                     + ["ERROR tests/test_b.py", "ERROR    root:app.py:3 something", "FAILED: auth billing", "25 failed in 1.00s"])
    got = read(tmp_path, text)
    assert got["failures"] == names[:20] and got["more"] == 6            # 5 more tests, and the file that could not be collected


def test_secrets_are_redacted(tmp_path):
    got = read(tmp_path, "FAILED a.py::t[password=hunter2secret]\nFAILED a.py::" + "x" * 400 + "\n")
    assert "hunter2secret" not in repr(got) and max(map(len, got["failures"])) <= 200


def test_no_readable_numbers(tmp_path):
    assert read(tmp_path, "all good\n") == {"numbers": None, "failures": [], "more": 0}
    assert testnumbers.read(tmp_path / "missing.log")["numbers"] is None


HOSTILE = {"numbers after Tests": "Tests " + " ".join(["1234"] * 40), "counts without an end": "Tests  " + "1 passed | " * 300 + "x",
           "spaces after FAIL": "FAIL" + " " * 3900 + "x", "pytest counts without an end": "1 passed, " * 390 + "x"}


@pytest.mark.parametrize("line", HOSTILE.values(), ids=HOSTILE.keys())
def test_a_hostile_line_does_not_hang_the_reader(tmp_path, line):
    """In a process of its own: a regular expression that backtracks holds the GIL, so nothing in this one could stop it."""
    log = tmp_path / "junction.log"
    log.write_text((line + "\n") * 500, encoding="utf-8")
    code = "import sys; sys.path.insert(0, sys.argv[1]); import testnumbers; print(testnumbers.read(sys.argv[2])['numbers'])"
    r = subprocess.run([sys.executable, "-c", code, str(Path(testnumbers.__file__).parent), str(log)], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0 and r.stdout.strip() == "None", r.stderr
