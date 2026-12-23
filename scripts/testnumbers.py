"""What a test suite's output says: how many tests passed and failed, and which failed. The exit code decides whether a suite is
green; this only makes the result readable. A run may hold many summaries (one per package): they are added up."""
from __future__ import annotations

import re

from projectview import redact

MAX_FAILURES, MAX_NAME, MAX_LINE = 20, 200, 4000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_TERM = r"\d+ (?:subtests )?(?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?|rerun)"
# the last line of a run, with or without «=»: only counts and the duration («… in 75.32s (0:01:15)» from a minute on)
_PY_SUMMARY = re.compile(r"^=*\s*(?:" + _TERM + r"(?:, )?)+ in \d+(?:\.\d+)?s(?: \((?:\d+ days?, )?\d+:\d\d:\d\d\))?\s*=*$")
# every separator is required: an optional one lets a line of numbers be split in exponentially many ways, and the match holds the GIL
_JS_SUMMARY = re.compile(r"^\s*Tests\s+\d+ [a-z]+(?: \| \d+ [a-z]+)*\s*\(\d+\)\s*$")          # never «Test Files»
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)\b")
_PY_FAILURE = re.compile(r"^(?:FAILED|ERROR) ([^\s\[]+(?:\[.*?\])?)(?: - .*)?$")        # the short summary; a name may hold spaces inside [ ]
_JS_FAILURE = re.compile(r"^\s*FAIL\s+(\S.* > .+)$")


def _failure(line: str) -> str:
    m = _PY_FAILURE.match(line)
    if m:
        return m.group(1) if "::" in m.group(1) or m.group(1).endswith(".py") else ""      # not a log line («ERROR    root:…»)
    m = _JS_FAILURE.match(line)
    return m.group(1).strip() if m else ""


def read(path) -> dict:
    """{numbers: {passed, failed, errors, skipped} or None when no summary could be read, failures: up to 20 names, more: the rest}."""
    totals, found, seen = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}, False, {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = _ANSI.sub("", raw[:MAX_LINE]).rstrip()
                if _PY_SUMMARY.match(line) or _JS_SUMMARY.match(line):
                    found = True
                    for n, what in _COUNT.findall(line):
                        totals["errors" if what.startswith("error") else what] += int(n)
                    continue
                name = _failure(line)
                if name:
                    seen.setdefault(name)
    except OSError:
        pass
    names = list(seen)
    return {"numbers": totals if found else None, "failures": [redact(n)[:MAX_NAME] for n in names[:MAX_FAILURES]],
            "more": max(0, len(names) - MAX_FAILURES)}
