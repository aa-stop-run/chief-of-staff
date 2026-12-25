"""Hiding credentials in something the user has to JUDGE (a command to allow), where hiding too much is worse than hiding too little.

Only the value is replaced, never what follows it, and a value that could hold a command (`$( )`, backticks, `;`, `|`, `&`, a redirection, a
line break) is shown as it is. Characters that cannot be seen, or that reorder the line, are written out.
"""
import re
import unicodedata

HIDDEN = "[removed]"
_NAME = r"(?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|passw(?:or)?d|passphrase|credentials?)"
# a literal: quoted (either kind, also escaped inside JSON) or bare, with nothing in it that a shell would run
_VALUE = r"""(?:\\?"[^"'`$;|&<>\n\\]+\\?"|'[^"'`$;|&<>\n\\]+'|[^\s"'`$;|&<>(){}\\,]+)"""
_URL_USER = r"(\b[a-z][a-z0-9+.-]*://[^/\s:@\"'`$;|&<>]+:)[^@\s/\"'`$;|&<>]+(?=@)"             # scheme://user:x@host
_RULES = [re.compile(p, re.I) for p in (
    rf"""(\b[\w.-]*{_NAME}[\w.-]*\\?["']?\s*[:=]\s*){_VALUE}""",                        # KEY=x, key: x, "key": "x"
    rf"(--?[\w-]*{_NAME}[\w-]*\s+)(?!-){_VALUE}",                                       # --password x
    rf"(\bauthorization\\?[\"']?\s*[:=]\s*\\?[\"']?(?:(?:bearer|basic|token)\s+)?)(?!bearer\b|basic\b|token\b){_VALUE}",
    rf"(\bbearer\s+)(?!\[){_VALUE}",
    _URL_USER,
)]
URL_USER = re.compile(_URL_USER, re.I)
SHAPES = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
                     r"|\bAKIA[0-9A-Z]{16}\b|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]+")
_PEM = re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----)[A-Za-z0-9+/=\s\\]*(-----END [A-Z ]*PRIVATE KEY-----)")


def mask(text: str) -> tuple:
    """(`text` without its credentials, whether anything was hidden)."""
    out = _PEM.sub(lambda m: m[1] + HIDDEN + m[2], text)
    for rule in _RULES:
        out = rule.sub(lambda m: m[1] + HIDDEN, out)
    out = SHAPES.sub(HIDDEN, out)
    return out, out != text


def visible(text: str) -> str:
    """Invisible and reordering characters written out as <U+XXXX>; line breaks and tabs stay."""
    return "".join(c if c in "\n\t" or unicodedata.category(c)[0] != "C" else f"<U+{ord(c):04X}>" for c in text)
