"""«Model profiles» in Settings: adding, editing and removing the models reached through another endpoint.

The fields live in `model_profiles` of projects.json. A profile made here also has `api` (the address, the model and the command that
prints the key) and a Claude Code settings file that is GENERATED from it, `<home>/profiles/<name>.settings.json`: it blanks everything
that could send the user's own credentials to that server, and every start writes it again. A profile written by hand keeps its own file,
which the Chief never opens. The Chief never receives, reads or keeps a key: only the command, which Claude Code runs.

`prepare` does what is slow (the health probe, `claude agents`) with no lock held; `commit` and `remove` run while the requests are held
(`Features.holding`) and take the file's lock inside it. The page composes the sentences; `problems` are messages, translated by the route."""
import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import atomicio
import chief
import home
import masking
import pipelines_store
import profilerules as rules
import usage

API_FIELDS = ("base_url", "model", "small_model", "context", "key_command")
COMMON_FIELDS = ("health", "fallback", "max_running", "local", "prices")
KEYS = ("model_profiles", "prices", "removed_profiles", "models")       # what a save here puts in effect
BLANK = ("ANTHROPIC_API_KEY", "ANTHROPIC_CUSTOM_HEADERS", "DISABLE_TELEMETRY", "DO_NOT_TRACK", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
         "CLAUDE_CODE_DISABLE_FEATURE_FLAGS", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
         "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD")
MAX_SHOWN = 80

NOT_OBJECTS = "model_profiles and prices in projects.json must be objects: fix them first"
UNKNOWN = "unknown profile"
UNKNOWN_FIELD = "unknown field: {0}"
NOTHING = "nothing to save"
LOCAL_BAD = "local must be true or false"
BOTH = "a local model costs nothing: choose local or the prices, not both"
CHANGED = "this profile changed meanwhile: try again"
FILE_EXISTS = "there already is a file at {0}: if a previous attempt left it, delete it by hand and try again"
FILE_FAILED = "the profile's settings file could not be written ({0})"
CONFIG_FAILED = "projects.json could not be written ({0}): nothing was saved"
LIVE_UNKNOWN = "Claude Code did not say which workers are running: try again"
MESSAGES = (NOT_OBJECTS, UNKNOWN, UNKNOWN_FIELD, NOTHING, LOCAL_BAD, BOTH, CHANGED, FILE_EXISTS, FILE_FAILED, CONFIG_FAILED, LIVE_UNKNOWN)

PROBLEMS: dict = {}                   # profile -> why its generated file was not written at start-up


# ---------------------------------------------------------------- the generated file
def path_of(name: str) -> Path:
    return Path(chief.HOME) / "profiles" / f"{name}.settings.json"


def settings_for(api: dict) -> dict:
    """The Claude Code settings of a generated profile. An empty value is an override, not a leftover: without it the user's own login,
    key, headers, provider or telemetry choice would reach the worker. (The telemetry choice switches off the auto mode's checks, which only
    a worker dispatched with `--mode auto` still uses.)"""
    model, context, command = api["model"], str(api["context"]), api["key_command"]
    env = {"ANTHROPIC_BASE_URL": api["base_url"], "ANTHROPIC_AUTH_TOKEN": "" if command else "no-auth", "ANTHROPIC_MODEL": model,
           "ANTHROPIC_DEFAULT_FABLE_MODEL": model, "ANTHROPIC_DEFAULT_OPUS_MODEL": model, "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
           "ANTHROPIC_DEFAULT_HAIKU_MODEL": api["small_model"] or model, "CLAUDE_CODE_SUBAGENT_MODEL": model, "CLAUDE_CODE_AUTO_MODE_MODEL": model,
           "CLAUDE_CODE_MAX_CONTEXT_TOKENS": context}
    if api["context"] >= rules.COMPACT_MIN:
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = context
    return {"env": {**env, **dict.fromkeys(BLANK, "")}, "apiKeyHelper": command, "customHeadersHelper": ""}


def _text(api: dict) -> str:
    return json.dumps(settings_for(api), ensure_ascii=False, indent=2) + "\n"


def _why(e: OSError) -> str:
    return e.strerror or type(e).__name__


def create_file(name: str, api: dict) -> None:
    """Write the file of a new profile, never over one that exists (nor through a link)."""
    path = path_of(name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError(FILE_EXISTS.format(path)) from None
    except OSError as e:
        raise ValueError(FILE_FAILED.format(_why(e))) from e
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(_text(api))
    except OSError as e:
        path.unlink(missing_ok=True)
        raise ValueError(FILE_FAILED.format(_why(e))) from e


def write_file(name: str, api: dict) -> None:
    atomicio.write_text(path_of(name), _text(api), mode=0o600)


def _moved(name: str, raw) -> bool:
    """A generated profile whose file is in another data folder: the Chief's home was moved or copied."""
    return (isinstance(raw, dict) and isinstance(raw.get("api"), dict) and bool(rules.NAME_NEW.fullmatch(name))
            and str(raw.get("settings")).replace("\\", "/").endswith(f"/profiles/{name}.settings.json") and not rules.is_generated(name, raw, chief.HOME))


def rewrite_all() -> None:
    """At start-up, before any worker is launched: write every generated file again, without reading it, so it always has what this version
    of the Chief puts there. One that cannot be written stays as it was, with the reason in PROBLEMS. Raises ValueError when projects.json
    cannot be read (nothing is written then)."""
    PROBLEMS.clear()
    moved = []
    for name, raw in chief.config_map("model_profiles", home.read_strict(chief.HOME) or {}).items():
        elsewhere = _moved(name, raw)
        if not (elsewhere or rules.is_generated(name, raw, chief.HOME)):
            continue
        try:
            write_file(name, rules.check_api(raw["api"], chief.SENSITIVE_DIRS))
        except ValueError as e:
            PROBLEMS[name] = str(e)
        except OSError as e:
            PROBLEMS[name] = FILE_FAILED.format(_why(e))
        else:
            if elsewhere:
                moved.append(name)
    if moved:
        with chief.config_edit() as fresh:
            profiles = {n: {**p, "settings": str(path_of(n))} if n in moved and _moved(n, p) else p for n, p in _maps(fresh)[0].items()}
            _store({**fresh, "model_profiles": profiles})


# ---------------------------------------------------------------- shared by the two actions
def _maps(cfg: dict) -> tuple:
    profiles, prices = cfg.get("model_profiles") or {}, cfg.get("prices") or {}
    if not (isinstance(profiles, dict) and isinstance(prices, dict)):
        raise ValueError(NOT_OBJECTS)
    return profiles, prices


def _names(value) -> list:
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def _menu(cfg: dict, profiles: dict) -> list:
    """The models of the menu that are not profiles."""
    return [m for m in (_names(cfg.get("models")) or rules.DEFAULT_MODELS) if m not in profiles or rules.read_entry(m, profiles[m])[0] is None]


def _store(new: dict) -> None:
    """Write projects.json and put these keys in effect. Inside `config_edit`."""
    try:
        chief._write_config(new)
    except OSError as e:
        raise ValueError(CONFIG_FAILED.format(_why(e))) from e
    chief.CFG = {**{k: v for k, v in chief.CFG.items() if k not in KEYS}, **{k: new[k] for k in KEYS if k in new}}


def live_workers() -> "dict | None":
    """{id: state} of the background sessions that are open: a worker in one may still talk to its profile's server. None when Claude Code
    could not be asked. It takes seconds: never with a lock held."""
    sessions = chief.sessions_checked()
    if sessions is None:
        return None
    states = {s.get("id"): chief.session_state(s) for s in sessions}
    return {i: state for i, state in states.items() if i and state in chief.ACTIVE}


def _workers_of(name: str, live: dict) -> list:
    return [{"name": w.get("name", ""), "id": w["id"], "state": live[w["id"]]} for w in chief.load_workers()
            if w.get("profile") == name and w.get("id") in live]


# ---------------------------------------------------------------- adding and editing
@dataclass(frozen=True)
class Built:
    """What a change makes of an entry."""
    entry: dict
    prices: dict
    generated: bool
    endpoint: bool                    # the address, the model, the window or the command change
    asks: bool                        # …and the command would hand the key to an address the user has not confirmed
    fallback: bool
    notices: list


@dataclass(frozen=True)
class Draft:
    name: str
    create: bool
    changes: dict
    expect: str
    before: object                    # the entry as `prepare` read it
    health: dict
    url: str
    live: "dict | None" = field(default_factory=dict)


def _health_default(base: str) -> str:
    return f"{base}/v1/models"


def _apply_api(name: str, old: dict, changes: dict, create: bool, which) -> tuple:
    """(new `api`, whether it changes, whether the command needs the user's eyes)."""
    was = old.get("api") if isinstance(old.get("api"), dict) else {}
    clean = rules.check_api({**was, **{k: changes[k] for k in API_FIELDS if k in changes}}, chief.SENSITIVE_DIRS,
                            which if create or "key_command" in changes else None)
    differs = {k for k in API_FIELDS if (was.get(k) or "") != clean[k]}
    return {**was, **clean}, bool(differs), bool(clean["key_command"]) and (create or bool(differs & {"base_url", "key_command"}))


def _apply_health(entry: dict, old: dict, changes: dict, create: bool, notices: list) -> None:
    """The health address of `entry`: what was sent; else the default of a new profile; else it follows the API's while it was its default."""
    if "health" in changes:
        url = rules.check_health(changes["health"])
    elif create:
        url = _health_default(entry["api"]["base_url"])
    else:
        url, was = old.get("health"), old.get("api") if isinstance(old.get("api"), dict) else {}
        now = (entry.get("api") or {}).get("base_url") if isinstance(entry.get("api"), dict) else None
        if now and url and was.get("base_url") != now:
            if url == _health_default(str(was.get("base_url")).rstrip("/")):
                url = _health_default(now)
            else:
                notices.append("health_kept")
    entry.pop("health", None)
    if url:
        entry["health"] = url


def _apply_cost(name: str, entry: dict, prices: dict, changes: dict) -> dict:
    """`local` and the prices exclude each other: the one that is sent takes the other's place. Returns the new `prices`."""
    local, given = changes.get("local"), changes.get("prices")
    if local not in (None, True, False) or isinstance(local, int) and not isinstance(local, bool):
        raise ValueError(LOCAL_BAD)
    if local and given is not None:
        raise ValueError(BOTH)
    out = dict(prices)
    if "local" in changes:
        entry.pop("local", None)
        if local:
            entry["local"] = True
    if given is not None:
        out[name] = rules.check_prices(given)
        entry.pop("local", None)
    elif "prices" in changes or (local and not rules.is_real_model(name)):
        out.pop(name, None)
    return out


def _drop_old_zero(name: str, prices: dict, removed: list) -> tuple:
    """(prices without the zero that removing a local profile of this name left behind, whether there was one)."""
    left = prices.get(name)
    if name in removed and isinstance(left, dict) and all(left.get(k) == 0 for k in usage.PRICE_FIELDS):
        return {k: v for k, v in prices.items() if k != name}, True
    return prices, False


def _build(name: str, create: bool, changes: dict, cfg: dict, which=None) -> Built:
    """The entry that `changes` ask for, on top of what `cfg` has. Raises ValueError with the reason; changes nothing."""
    profiles, prices = _maps(cfg)
    if create:
        rules.check_name(name, profiles, _menu(cfg, profiles), chief.WINDOWS_RESERVED)
    elif name not in profiles:
        raise ValueError(UNKNOWN)
    old = profiles[name] if isinstance(profiles.get(name), dict) else {}
    generated = create or rules.is_generated(name, old, chief.HOME)
    for key in changes:
        if key not in (*COMMON_FIELDS, *(API_FIELDS if generated else ("settings",))):
            raise ValueError(UNKNOWN_FIELD.format(masking.mask(str(key))[0][:MAX_SHOWN]))
    if not (create or changes):
        raise ValueError(NOTHING)
    entry, notices, endpoint, asks = dict(old), [], False, False
    if generated:
        entry["settings"] = str(path_of(name))
        entry["api"], endpoint, asks = _apply_api(name, old, changes, create, which)
        if entry["api"]["context"] < rules.COMPACT_MIN:
            notices.append("context_small")
    elif "settings" in changes:
        entry["settings"] = rules.check_settings_path(changes["settings"], chief.HOME)
    _apply_health(entry, old, changes, create, notices)
    if "max_running" in changes:
        entry.pop("max_running", None)
        if rules.check_max_running(changes["max_running"]):
            entry["max_running"] = changes["max_running"]
    if create:
        prices, zero = _drop_old_zero(name, prices, _names(cfg.get("removed_profiles")))
        if zero and not changes.get("local"):
            notices.append("old_costs")
    prices = _apply_cost(name, entry, prices, changes)
    if "fallback" in changes:
        menu = [m for m in _menu(cfg, profiles) if rules.MODEL_OK.match(m)]
        entry["fallback"] = rules.check_fallback(name, changes["fallback"], {**profiles, name: entry}, menu)
    clean, problems = rules.read_entry(name, entry)
    if clean is None:                                    # still something the Chief would ignore: say why instead of saving it
        raise ValueError(problems[0])
    if not generated and not Path(clean["settings"]).is_file():
        notices.append("settings_missing")
    if not clean["local"] and usage.prices_for(name, prices) is None:
        notices.append("no_price")
    return Built(entry, prices, generated, endpoint, asks, not create and (old.get("fallback") or "") != (entry.get("fallback") or ""), notices)


def _health(url: str) -> dict:
    """What the server answered just now, for the user to judge; it proves neither the protocol nor the key."""
    if not url:
        return {"code": None, "state": "none"}
    code = chief._probe_code(url)
    if not chief.answer_is_up(code):
        state = "down"
    elif 200 <= code < 300:
        state = "ok"
    else:
        state = {401: "auth", 403: "auth", 404: "missing"}.get(code, "other")
    return {"code": code, "state": state}


def prepare(body: dict) -> Draft:
    """Everything about a save that may take time, with no lock held: checks the fields, finds the command's program, asks the server's
    health address and, when workers that are running matter, which ones there are. Raises ValueError with the reason."""
    for key in body:
        if key not in ("name", "create", "changes", "expect"):
            raise ValueError(UNKNOWN_FIELD.format(masking.mask(str(key))[0][:MAX_SHOWN]))
    name, create, changes = body.get("name"), body.get("create") is True, body.get("changes", {})
    if not (isinstance(name, str) and isinstance(changes, dict)):
        raise ValueError(UNKNOWN)
    cfg = _read()
    built = _build(name, create, changes, cfg, shutil.which)
    url = rules.read_entry(name, built.entry)[0].get("health", "")
    return Draft(name=name, create=create, changes=changes, expect=str(body.get("expect") or ""), before=_maps(cfg)[0].get(name), health=_health(url), url=url,
                 live=live_workers() if built.endpoint and not create else {})


def _read() -> dict:
    cfg = home.read_strict(chief.HOME)
    return home.read_config(chief.HOME) if cfg is None else cfg


def _reasons(draft: Draft, built: Built, features) -> list:
    """What the user has to see before this is saved."""
    out = []
    if built.asks:
        api = built.entry["api"]
        out.append({"code": "command", "url": masking.visible(api["base_url"]), "command": masking.visible(api["key_command"])})
    if built.endpoint and not draft.create:
        workers = _workers_of(draft.name, draft.live or {})
        if draft.live is None:
            out.append({"code": "live_unknown"})
        elif workers:
            out.append({"code": "live", "workers": workers})
    waiting = features.waiting_on(draft.name) if built.fallback else []
    if waiting:
        out.append({"code": "queue", "requests": waiting})
    return out


def _expect(draft: Draft, built: Built, reasons: list) -> str:
    """Stands for exactly what was shown. A worker's state is left out: it changes by itself."""
    shown = [{**r, "workers": sorted(w["id"] for w in r["workers"])} if "workers" in r else r for r in reasons]
    text = json.dumps([draft.name, built.entry.get("api"), shown, draft.changes], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def commit(draft: Draft, features) -> dict:
    """Save what `prepare` looked at, while the requests are held. Everything is checked again on the file as it is now. With something the
    user has to see first, nothing is written: {"saved": False, "confirm": {"reasons", "expect"}}."""
    with chief.config_edit() as fresh:
        profiles = _maps(fresh)[0]
        if profiles.get(draft.name) != draft.before:
            raise ValueError(CHANGED)
        built = _build(draft.name, draft.create, draft.changes, fresh)
        reasons = _reasons(draft, built, features)
        if reasons:
            expect = _expect(draft, built, reasons)
            if draft.expect != expect:
                return {"saved": False, "confirm": {"reasons": reasons, "expect": expect}}
        new = {**fresh, "model_profiles": {**profiles, draft.name: built.entry}}
        if built.prices or "prices" in fresh:
            new["prices"] = built.prices
        if draft.create and draft.name in _names(fresh.get("removed_profiles")):
            new["removed_profiles"] = [x for x in fresh["removed_profiles"] if x != draft.name]
        _write(draft, built, fresh, new)
    PROBLEMS.pop(draft.name, None)
    if draft.url:
        with chief._HEALTH_LOCK:
            chief._HEALTH[draft.url] = (time.time(), chief.answer_is_up(draft.health["code"]))
    return {"saved": True, "health": draft.health, "notices": built.notices}


def _write(draft: Draft, built: Built, fresh: dict, new: dict) -> None:
    """The two files of a save, in the order that leaves nothing half-way: a new profile's file first (deleted if projects.json fails); an
    edited one's last (the previous entry comes back if it fails)."""
    if draft.create:
        create_file(draft.name, built.entry["api"])
        try:
            _store(new)
        except BaseException:
            path_of(draft.name).unlink(missing_ok=True)
            raise
        return
    _store(new)
    if built.generated:
        try:
            write_file(draft.name, built.entry["api"])
        except OSError as e:
            _store(fresh)
            raise ValueError(FILE_FAILED.format(_why(e))) from e


# ---------------------------------------------------------------- removing
def look() -> dict:
    """What `remove` needs to know of the workers, asked before any lock: `known` first, so one launched meanwhile is noticed."""
    return {"known": {w.get("id") for w in chief.load_workers()}, "live": live_workers()}


def _pipelines_using(name: str) -> list:
    """The user's own pipelines with a step on `name` (a file that cannot be read cannot be used either)."""
    out = []
    for path in sorted(pipelines_store.user_dir(chief.HOME).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            steps = data.get("steps") or []
            if any(isinstance(s, dict) and s.get("model") == name for s in steps):
                out.append(str(data.get("name") or path.stem))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return out


def _uses(name: str, fresh: dict, features, seen: dict) -> dict:
    """Who still needs the profile, by kind (only the kinds with somebody)."""
    if seen["live"] is None:
        raise ValueError(LIVE_UNKNOWN)
    if any(w.get("profile") == name and w.get("id") not in seen["known"] for w in chief.load_workers()):
        raise ValueError(CHANGED)                         # launched after the sessions were asked about
    found = {"phases": [k for k, v in chief.config_map("phase_models", fresh).items() if v == name],
             "fallbacks": [n for n, p in _maps(fresh)[0].items() if n != name and isinstance(p, dict) and p.get("fallback") == name],
             "pipelines": _pipelines_using(name), "requests": features.profile_uses(name), "workers": _workers_of(name, seen["live"])}
    return {k: v for k, v in found.items() if v}


def remove(body: dict, features, seen: dict) -> dict:
    """Remove a profile, while the requests are held: {"removed": False, "uses"} when somebody still needs it. Its file is deleted only if
    the Chief wrote it. The name is remembered (`removed_profiles`): a launch with it would otherwise go to Anthropic. A name that is
    also a real Claude model stays usable, in the menu and at its own price."""
    name = body.get("name")
    with chief.config_edit() as fresh:
        profiles, prices = _maps(fresh)
        if not isinstance(name, str) or name not in profiles:
            raise ValueError(UNKNOWN)
        entry, real = profiles[name], rules.is_real_model(name)
        ignored = rules.read_entry(name, entry)[0] is None
        uses = {} if ignored and real else _uses(name, fresh, features, seen)      # an ignored «opus» is not what the requests on opus use
        if uses:
            return {"removed": False, "uses": uses}
        new = {**fresh, "model_profiles": {k: v for k, v in profiles.items() if k != name}}
        if not real:
            new["removed_profiles"] = [*(x for x in _names(fresh.get("removed_profiles")) if x != name), name]
            if isinstance(fresh.get("models"), list):
                new["models"] = [m for m in fresh["models"] if m != name]
            if not ignored and entry.get("local") is True and name not in prices:
                new["prices"] = {**prices, name: dict.fromkeys(usage.PRICE_FIELDS, 0)}     # what its workers already spent stays free
        _store(new)
        PROBLEMS.pop(name, None)
        left = _delete_file(name) if rules.is_generated(name, entry, chief.HOME) else ""
    return {"removed": True, "file_left": left}


def _delete_file(name: str) -> str:
    """Delete the generated file; its path when that failed."""
    try:
        path_of(name).unlink(missing_ok=True)
    except OSError:
        return str(path_of(name))
    return ""


# ---------------------------------------------------------------- what the section shows
def _shown(value) -> str:
    """A text of projects.json for the page; one that carries a key is not sent."""
    return value if isinstance(value, str) and not rules.looks_like_a_key(value) else ""


def _shown_url(value) -> str:
    """An address with the value of its secret parameters hidden."""
    text = masking.mask(value)[0] if isinstance(value, str) else ""
    return re.sub(r"([?&#;]([^=&#;]*)=)([^&#;]*)", lambda m: m[1] + masking.HIDDEN if rules.has_secret_params(f"?{m[2]}=x") and m[3] else m[0], text)


def _row(name: str, raw, prices: dict) -> dict:
    clean, problems = rules.read_entry(name, raw)
    raw = raw if isinstance(raw, dict) else {}
    generated = rules.is_generated(name, raw, chief.HOME)
    api = raw["api"] if generated else {}
    if any(isinstance(api.get(k), str) and api[k] and not _shown(api[k]) for k in API_FIELDS):
        problems = [*problems, rules.SECRET]
    if name in PROBLEMS and PROBLEMS[name] not in problems:
        problems = [*problems, PROBLEMS[name]]
    cached = chief.profile_cached(name) if clean and clean.get("health") else "none"
    own = prices.get(name) if isinstance(prices.get(name), dict) else {}
    price = {k: own[k] for k in usage.PRICE_FIELDS if isinstance(own.get(k), (int, float))}
    cap = raw.get("max_running")
    return {"name": name, "kind": "ignored" if clean is None else "generated" if generated else "manual", "generated": generated,
            "state": {True: "up", False: "down", None: "unknown"}.get(cached, "none"), "problems": problems, "real": rules.is_real_model(name),
            "settings": _shown(raw.get("settings")), "health": _shown_url(raw.get("health")), "fallback": _shown(raw.get("fallback")),
            "max_running": cap if isinstance(cap, int) else None, "local": raw.get("local") is True, "prices": price or None,
            **({"api": {"base_url": _shown_url(_shown(api.get("base_url"))), "model": _shown(api.get("model")), "small_model": _shown(api.get("small_model")),
                        "context": api.get("context") if isinstance(api.get("context"), int) else None, "key_command": _shown(api.get("key_command"))}} if generated else {})}


def view() -> dict:
    """The section «Model profiles» of Settings, from the configuration in effect. It opens no settings file and asks no server."""
    raw, prices = chief.CFG.get("model_profiles") or {}, chief.config_map("prices")
    broken = not isinstance(raw, dict)
    return {"profiles": [] if broken else [_row(n, p, prices) for n, p in raw.items()], "broken": broken,
            "menu": [m for m in chief.models() if m not in chief.model_profiles()], "anthropic_fallback": chief.anthropic_fallback(),
            "home_dir": str(Path(chief.HOME) / "profiles")}
