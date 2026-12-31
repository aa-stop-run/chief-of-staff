"""The rules of a model profile (`model_profiles` in projects.json), in one place: `chief.model_profiles` reads with them (what is not
valid is dropped, with the reason) and Settings saves with them (what is not valid is refused).

Pure: nothing is read, written, run or asked here. It must not import `chief`, which imports it and also runs as `__main__`. A refusal
never repeats what was received: it may be a key pasted in the wrong place."""
import math
import os
import re
import shlex
import unicodedata
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import masking
import usage

WINDOWS = os.name == "nt"
MODEL_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,79}$")
DEFAULT_MODELS = ("opus", "sonnet", "haiku")
HEALTH_URL_OK = re.compile(r"^https?://[^\s/@]+(/\S*)?$")
NAME_NEW = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}(?<!\.)")            # the name of a new profile: it also names its file
RESERVED = (*DEFAULT_MODELS, "fable", "default", "best", "opusplan", "inherit")      # what Claude Code itself understands as a model
MIN_CONTEXT, MAX_CONTEXT = 32000, 100_000_000                        # below the minimum Claude Code's own first request does not fit
COMPACT_MIN = 100000                                                  # the smallest value CLAUDE_CODE_AUTO_COMPACT_WINDOW takes
MAX_COMMAND, MAX_TEXT = 400, 400
_API = re.compile(r"https?://[^\s/?#]+(/[^\s?#]*)?", re.I)
_API_END = re.compile(r"/v1(/messages|/models)?/*$", re.I)
_SECRET_PARAM = re.compile(r"key|token|secret|pass|pwd|auth|sig|cred|chave|senha", re.I)

NAME_BAD = "invalid name: use lowercase letters, numbers, dots, hyphens or underscores (max. 40), starting with a letter or number"
NAME_RESERVED = "that name belongs to a Claude model or to the system: choose another one"
NAME_TAKEN = "there already is a model or a profile with that name"
SECRET = "this looks like a key or a password: the Chief never keeps one; write the command that prints it"
API_BAD = "the address and the model of the server are missing"
URL_BAD = "invalid API address: use http:// or https:// and the server's name"
URL_EXTRA = "the API address cannot have a user, a password, «?» or «#»"
URL_END = "Claude Code adds /v1/messages by itself: use {0}"
MODEL_BAD = "give the model's name as the server knows it, without spaces"
MODEL_REAL = "Claude Code would take that name for a real Claude model: give the model another name on the server"
CONTEXT_BAD = "the context window must be a whole number of at least 32000 tokens"
HEALTH_BAD = "invalid health address: use http:// or https:// without a user or a password"
HEALTH_SECRET = "the health address cannot carry a key or a password"
HEALTH_HIDDEN = "the health address has a hidden part: write it whole, or leave it as it was"
FALLBACK_BAD = "unknown fallback: choose another profile, a model of the menu or Anthropic"
FALLBACK_LOOP = "that fallback comes back to this same profile"
MAX_BAD = "the most at once must be a whole number of 1 or more, or empty"
PRICES_BAD = "the prices must be numbers of 0 or more, with at least the input and the output"
PATH_BAD = "give the full path of the settings file (it may start with ~)"
PATH_OURS = "that folder is for the files the Chief writes: keep yours somewhere else"
COMMAND_BAD = "the command must be a single line of at most 400 characters, with its quotes closed"
COMMAND_ECHO = "a command that only prints a text would have the key written in it: use one that reads it from a file or a password manager"
COMMAND_DIR = "the command reads a sensitive folder (.ssh, .aws, .gnupg or .kube): keep the key somewhere else"
COMMAND_MISSING = "the command's program was not found on this machine: give its full path"
IGNORED_NAME = "ignored: the name cannot be used for a profile"
IGNORED_OBJECT = "ignored: the entry is not an object"
IGNORED_SETTINGS = "ignored: it has no settings file"
IGNORED_RELATIVE = "ignored: the path of the settings file must be absolute"
HEALTH_DROPPED = "the health address is not valid: it is not used"
FALLBACK_DROPPED = "the fallback is not valid: it is not used"
MAX_DROPPED = "max_running is not a whole number of 1 or more: there is no limit"
MESSAGES = (NAME_BAD, NAME_RESERVED, NAME_TAKEN, SECRET, API_BAD, URL_BAD, URL_EXTRA, URL_END, MODEL_BAD, MODEL_REAL, CONTEXT_BAD, HEALTH_BAD, HEALTH_SECRET,
            HEALTH_HIDDEN, FALLBACK_BAD, FALLBACK_LOOP, MAX_BAD, PRICES_BAD, PATH_BAD, PATH_OURS, COMMAND_BAD, COMMAND_ECHO, COMMAND_DIR, COMMAND_MISSING,
            IGNORED_NAME, IGNORED_OBJECT, IGNORED_SETTINGS, IGNORED_RELATIVE, HEALTH_DROPPED, FALLBACK_DROPPED, MAX_DROPPED)


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _one_line(text: str) -> bool:
    return not any(unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in text)


def looks_like_a_key(text: str) -> bool:
    """A known shape of key, a private key, or a password inside an address. Not `masking.mask`: it also hides what follows
    `--secret`, and `gcloud … --secret litellm` is a good command."""
    return bool(masking.SHAPES.search(text) or "PRIVATE KEY-----" in text or masking.URL_USER.search(text))


# ---------------------------------------------------------------- the name
def is_real_model(name: str) -> bool:
    """Whether Claude Code would take `name` for one of Anthropic's models (also behind a provider's prefix)."""
    low = str(name).lower().removesuffix("[1m]")
    return low in RESERVED or any(part.startswith("claude") for part in re.split(r"[/.:]", low))


def check_name(name, taken, menu, windows_reserved) -> None:
    if not (isinstance(name, str) and NAME_NEW.fullmatch(name)):
        raise ValueError(NAME_BAD)
    if is_real_model(name) or name.split(".")[0] in windows_reserved:
        raise ValueError(NAME_RESERVED)
    if name in {str(x).lower() for x in (*taken, *menu)}:
        raise ValueError(NAME_TAKEN)


# ---------------------------------------------------------------- the endpoint (only of the profiles the Chief generates)
def _check_base(url) -> str:
    if not isinstance(url, str) or len(url) > MAX_TEXT or not _one_line(url):
        raise ValueError(URL_BAD)
    url = url.strip()
    if looks_like_a_key(url):
        raise ValueError(SECRET)
    if any(c in url for c in "?#@"):
        raise ValueError(URL_EXTRA)
    try:
        ok = _API.fullmatch(url) and urlsplit(url).hostname and (urlsplit(url).port or True)
    except ValueError:                                  # an impossible port, a broken [IPv6]
        ok = False
    if not ok:
        raise ValueError(URL_BAD)
    if _API_END.search(url):
        raise ValueError(URL_END.format(_API_END.sub("", url).rstrip("/")))
    return url.rstrip("/")


def _check_model(value) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT or not _one_line(value) or any(c.isspace() for c in value):
        raise ValueError(MODEL_BAD)
    if looks_like_a_key(value):
        raise ValueError(SECRET)
    low = value.lower()
    if "claude" in low or "[1m]" in low or low in RESERVED:
        raise ValueError(MODEL_REAL)
    return value


def check_api(api, sensitive_dirs=(), which=None) -> dict:
    """The clean `api` of a generated profile. `which` (finds a program) is only given when it is being saved: at start-up a program
    that is missing does not make the file wrong."""
    if not isinstance(api, dict):
        raise ValueError(API_BAD)
    context, command = api.get("context"), api.get("key_command")
    out = {"base_url": _check_base(api.get("base_url")), "model": _check_model(api.get("model")),
           "small_model": _check_model(api["small_model"]) if api.get("small_model") not in (None, "") else ""}
    if not (_whole(context) and MIN_CONTEXT <= context <= MAX_CONTEXT):
        raise ValueError(CONTEXT_BAD)
    if command not in (None, ""):
        check_command(command, sensitive_dirs, which)
    return {**out, "context": context, "key_command": command.strip() if command else ""}


def check_command(command, sensitive_dirs, which=None) -> None:
    """The command that prints the key. It is never run here. These refusals catch slips, not somebody determined (`sh -c …` passes)."""
    if not isinstance(command, str) or len(command) > MAX_COMMAND or not _one_line(command):
        raise ValueError(COMMAND_BAD)
    if looks_like_a_key(command):
        raise ValueError(SECRET)
    try:
        words = shlex.split(command, posix=not WINDOWS)
    except ValueError:
        words = []
    program = words[0].strip("\"'") if words else ""
    if not program:
        raise ValueError(COMMAND_BAD)
    if re.split(r"[\\/]", program)[-1].lower().removesuffix(".exe") in ("echo", "printf"):
        raise ValueError(COMMAND_ECHO)
    if set(re.split(r"""[\\/\s"'=:;|&<>(){}]+""", command.lower())) & set(sensitive_dirs):
        raise ValueError(COMMAND_DIR)
    if which and not (WINDOWS and program.lower() == "type") and not which(os.path.expanduser(program)):
        raise ValueError(COMMAND_MISSING)


# ---------------------------------------------------------------- the fields every profile has
def check_health(url) -> str:
    if url in (None, ""):
        return ""
    if not isinstance(url, str) or len(url) > MAX_TEXT:
        raise ValueError(HEALTH_BAD)
    url = url.strip()
    if masking.HIDDEN in url:                           # the page shows a stored secret like this: it must never be saved as the address
        raise ValueError(HEALTH_HIDDEN)
    if looks_like_a_key(url):
        raise ValueError(SECRET)
    if not (HEALTH_URL_OK.match(url) and _one_line(url)):
        raise ValueError(HEALTH_BAD)
    if has_secret_params(url):
        raise ValueError(HEALTH_SECRET)
    return url


def has_secret_params(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return any(_SECRET_PARAM.search(k) for part in (parts.query, parts.fragment) for k, _ in parse_qsl(part, keep_blank_values=True))


def check_fallback(name: str, fallback, raw_profiles: dict, menu) -> str:
    """`fallback` for the profile `name`: "" (Anthropic), a model of `menu` or a usable profile whose own chain does not come back to
    `name`. It follows the configuration that is about to be saved; whoever walks a chain to launch is always `chief.walk_chain`."""
    if fallback in (None, ""):
        return ""
    if fallback == name:
        raise ValueError(FALLBACK_LOOP)
    if not isinstance(fallback, str) or not (fallback in menu or (fallback in raw_profiles and read_entry(fallback, raw_profiles[fallback])[0])):
        raise ValueError(FALLBACK_BAD)
    seen, at = set(), fallback
    while isinstance(at, str) and at in raw_profiles and at not in seen:
        seen.add(at)
        at = raw_profiles[at].get("fallback") if isinstance(raw_profiles[at], dict) else None
        if at == name:
            raise ValueError(FALLBACK_LOOP)
    return fallback


def check_max_running(value) -> "int | None":
    if value is None:
        return None
    if not (_whole(value) and value >= 1):
        raise ValueError(MAX_BAD)
    return value


def check_prices(prices) -> dict:
    """The five prices (USD per million tokens); the ones of the cache follow the input when they are not given."""
    if not isinstance(prices, dict) or any(k not in usage.PRICE_FIELDS for k in prices):
        raise ValueError(PRICES_BAD)
    out = {k: prices.get(k) if prices.get(k) is not None or k == "output" else prices.get("input") for k in usage.PRICE_FIELDS}
    for v in out.values():
        try:
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
        except OverflowError:
            ok = False
        if not ok:
            raise ValueError(PRICES_BAD)
    return out


def check_settings_path(path, home) -> str:
    """The settings file of a manual profile, as the user wrote it. Never one in the Chief's own folder: that one is rewritten."""
    if not isinstance(path, str) or not path.strip() or len(path) > 4 * MAX_TEXT or not _one_line(path):
        raise ValueError(PATH_BAD)
    path = path.strip()
    if looks_like_a_key(path):
        raise ValueError(SECRET)
    full = os.path.expanduser(path)
    if not os.path.isabs(full):
        raise ValueError(PATH_BAD)
    ours = Path(home) / "profiles"
    for a, b in ((os.path.normpath(full), os.path.normpath(ours)), (os.path.realpath(full), os.path.realpath(ours))):
        a, b = os.path.normcase(a), os.path.normcase(b)
        if a == b or a.startswith(b + os.sep):
            raise ValueError(PATH_OURS)
    return path


# ---------------------------------------------------------------- reading
def read_entry(name, raw) -> tuple:
    """(the profile as the Chief uses it, or None when it is ignored; the reasons for what was dropped)."""
    if not (isinstance(name, str) and MODEL_OK.match(name) and name not in DEFAULT_MODELS):
        return None, [IGNORED_NAME]                    # a profile may not take the name of a real model («opus»)
    if not isinstance(raw, dict):
        return None, [IGNORED_OBJECT]
    settings = raw.get("settings")
    if not (isinstance(settings, str) and settings.strip() and "\n" not in settings):
        return None, [IGNORED_SETTINGS]
    settings = str(Path(os.path.expanduser(settings.strip())))
    if not Path(settings).is_absolute():               # checked here, used from the project's folder: only an absolute path is the same
        return None, [IGNORED_RELATIVE]
    cap, health, fallback = raw.get("max_running"), raw.get("health"), raw.get("fallback")
    out, problems = {"settings": settings, "local": raw.get("local") is True, "max_running": cap if _whole(cap) and cap >= 1 else None}, []
    if cap is not None and out["max_running"] is None:
        problems.append(MAX_DROPPED)
    if isinstance(health, str) and HEALTH_URL_OK.match(health.strip()):
        out["health"] = health.strip()
    elif health not in (None, ""):
        problems.append(HEALTH_DROPPED)
    if fallback == "" or (isinstance(fallback, str) and MODEL_OK.match(fallback)):
        out["fallback"] = fallback
    elif fallback is not None:
        problems.append(FALLBACK_DROPPED)
    return out, problems


def is_generated(name, raw, home) -> bool:
    """Whether the profile's settings file is the Chief's own (it writes and deletes it); every other profile is the user's."""
    return (isinstance(raw, dict) and isinstance(raw.get("api"), dict) and bool(NAME_NEW.fullmatch(str(name)))
            and raw.get("settings") == str(Path(home) / "profiles" / f"{name}.settings.json"))
