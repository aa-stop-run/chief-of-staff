"""The API error a worker's session stopped at, read from the end of its Claude Code log.

Claude Code retries a failed call by itself; when it gives up it writes the error as an assistant line and the session stops there,
open and with nothing to do. `tail_error` finds that line and says whether starting the phase again may help. A usage limit is not
one of these errors: `planusage.tail_notice` reads it and it has a restart of its own.
"""
import json

import planusage
import workerlog

MAX_TEXT = 200
FINAL = frozenset({"authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error", "invalid_request",
                   "model_not_found", "max_output_tokens", "cloud_credential_error"})
TEMPORARY = frozenset({"server_error", "rate_limit"})
TEMPORARY_API = frozenset({"connection_failed", "request_timeout"})


def _name(value) -> str:
    return value if isinstance(value, str) else ""


def is_temporary(entry: dict) -> bool:
    """May the same call work a few minutes later? What is not known to pass is taken as final: it is shown, not repeated."""
    error, status = _name(entry.get("error")), entry.get("apiErrorStatus")
    if error in FINAL:
        return False
    if error in TEMPORARY or _name(entry.get("apiError")) in TEMPORARY_API:
        return True
    return type(status) is int and (status in (408, 429) or status >= 500)


def _text(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    said = workerlog.clean(content if isinstance(content, str) else "")
    return (said or _name(entry.get("error")) or "API error")[:MAX_TEXT]


def _found(entry: dict) -> "dict | None":
    if entry.get("type") != "assistant" or entry.get("isApiErrorMessage") is not True or entry.get("isSidechain") is True:
        return None
    at = planusage._local(entry.get("timestamp"))
    return {"at": at.isoformat(timespec="seconds"), "temporary": is_temporary(entry), "text": _text(entry)} if at else None


def tail_error(path) -> "dict | None":
    """{at, temporary, text} of the latest API error the session has not moved on from, or None: there is none, the model or a
    person spoke after it, or a usage limit is what stops the session (before or after the error)."""
    found = None
    for line in reversed(planusage._tail(path)):
        try:
            entry = json.loads(line)
            if planusage._notice_text(entry):
                return None
            if planusage._continues(entry):
                break
            found = found or _found(entry)
        except (ValueError, AttributeError):         # a line cut short, or not an entry
            continue
    return found
