"""The API error a session stopped at (scripts/apierror.py): which one, whether trying again may help, and when there is none."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apierror  # noqa: E402
import chief  # noqa: E402
from test_api_retry import AT, LOST, failed_call, reply, stopped  # noqa: E402
from test_planusage import NOTICE, log_line, zulu  # noqa: E402

LATER = AT + timedelta(minutes=5)
WEEKLY = "You've hit your weekly limit · resets Mon 12:00am"


def read(tmp_path, *lines):
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(lines), encoding="utf-8")
    return apierror.tail_error(p)


def test_the_real_case_is_read(tmp_path):
    assert read(tmp_path, *stopped()) == {"at": AT.isoformat(), "temporary": True, "text": LOST}


@pytest.mark.parametrize("fields,temporary", [
    ({"error": "server_error", "apiError": "connection_failed", "streamCutCause": "stale_connection"}, True),
    ({"error": "server_error", "streamCutCause": "server_error"}, True),
    ({"error": "server_error", "apiError": "request_timeout"}, True),
    ({"error": "server_error", "apiError": "connection_failed", "connection_code": "EAI_AGAIN"}, True),
    ({"error": "server_error", "apiErrorStatus": 500}, True),
    ({"error": "server_error", "apiErrorStatus": 529}, True),
    ({"error": "rate_limit", "apiErrorStatus": 429}, True),            # a momentary one: without the text of a plan's limit
    ({"error": "unknown", "apiErrorStatus": 503}, True),
    ({"error": None, "apiErrorStatus": 408}, True),
    ({"error": None, "apiError": "request_timeout"}, True),
    ({"error": "invalid_request", "apiErrorStatus": 400}, False),
    ({"error": "authentication_failed", "apiErrorStatus": 401}, False),
    ({"error": "billing_error", "apiErrorStatus": 500}, False),        # what it is wins over the number
    ({"error": "oauth_org_not_allowed"}, False),
    ({"error": "account_on_hold"}, False),
    ({"error": "model_not_found", "apiErrorStatus": 404}, False),
    ({"error": "max_output_tokens"}, False),
    ({"error": "cloud_credential_error"}, False),
    ({"error": "unknown"}, False),
    ({"error": None}, False),
    ({"error": "something_new", "apiErrorStatus": "500"}, False),
    ({"error": ["server_error"], "apiErrorStatus": True}, False)])
def test_which_errors_are_temporary(tmp_path, fields, temporary):
    assert read(tmp_path, reply(AT - timedelta(minutes=1)), failed_call(text="API Error", **fields))["temporary"] is temporary


@pytest.mark.parametrize("lines", [
    [failed_call(AT, WEEKLY, "rate_limit"), failed_call(LATER)],
    [log_line("system", AT, NOTICE), failed_call(LATER)],
    [failed_call(AT), failed_call(LATER, WEEKLY, "rate_limit")],
    [failed_call(AT, "You've hit your session limit", "rate_limit")]])
def test_a_usage_limit_wins(tmp_path, lines):
    assert read(tmp_path, *lines) is None


@pytest.mark.parametrize("line", [reply(LATER), log_line("user", LATER, "carry on")])
def test_a_session_that_carried_on_has_no_error(tmp_path, line):
    assert read(tmp_path, *stopped(), line) is None


@pytest.mark.parametrize("line", [
    log_line("user", LATER, "<task-notification>done</task-notification>"),
    log_line("user", LATER, [{"type": "tool_result", "content": "ok"}])])
def test_what_claude_code_writes_by_itself_does_not_hide_the_error(tmp_path, line):
    assert read(tmp_path, *stopped(), line)["text"] == LOST


def test_the_latest_error_counts(tmp_path):
    e = read(tmp_path, *stopped(), failed_call(LATER, "Prompt is too long", "invalid_request"))
    assert (e["at"], e["temporary"], e["text"]) == (LATER.isoformat(), False, "Prompt is too long")


def test_retries_of_claude_code_are_not_a_stop(tmp_path):
    retrying = json.dumps({"type": "system", "subtype": "api_error", "timestamp": zulu(AT), "error": {"status": 529}})
    assert read(tmp_path, reply(AT - timedelta(minutes=1)), retrying) is None


def test_a_sub_agents_error_is_ignored(tmp_path):
    assert read(tmp_path, reply(AT - timedelta(minutes=1)), failed_call(isSidechain=True)) is None


def test_credentials_never_reach_the_text(tmp_path):
    e = read(tmp_path, failed_call(text="API Error: token=abc123secret " + "x" * 400))
    assert "abc123secret" not in e["text"] and "[removed]" in e["text"] and len(e["text"]) <= 200


def test_an_error_without_words_says_its_name(tmp_path):
    assert read(tmp_path, failed_call(text=""))["text"] == "server_error"
    assert read(tmp_path, failed_call(text="", error=None))["text"] == "API error"


def test_unreadable_logs_have_no_error(tmp_path):
    assert apierror.tail_error(tmp_path / "none.jsonl") is None
    no_time = json.dumps({**json.loads(failed_call()), "timestamp": "?"})
    assert read(tmp_path, no_time) is None
    odd = json.dumps({"type": "assistant", "isApiErrorMessage": True, "message": "text", "timestamp": zulu(LATER)})
    assert read(tmp_path, *stopped(), odd, "[]", "7", '{"type": "assi')["text"] == LOST


def test_only_the_end_of_a_long_log_is_read(tmp_path):
    assert read(tmp_path, reply(AT - timedelta(minutes=9), "x" * 400_000), failed_call())["text"] == LOST


def test_the_chief_reads_the_error_of_a_worker(tmp_path, monkeypatch):
    p = tmp_path / "w.jsonl"
    p.write_text("\n".join(stopped()), encoding="utf-8")
    monkeypatch.setattr(chief, "load_workers", lambda: [{"id": "abcd1234", "cwd": "/x"}])
    monkeypatch.setattr(chief.usage, "find_transcript", lambda wid, cwd: p if (wid, cwd) == ("abcd1234", "/x") else None)
    assert chief.worker_api_error("abcd1234")["text"] == LOST and chief.worker_api_error("other") is None
    p.write_text("\n".join([*stopped(), reply(LATER)]), encoding="utf-8")
    assert chief.worker_api_error("abcd1234") is None                  # the cache follows the file
