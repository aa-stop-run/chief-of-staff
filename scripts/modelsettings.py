"""«Models» in Settings: the model and effort of each phase, the exceptions per request type and the fallback to Anthropic
(`phase_models`, `phase_efforts` and `anthropic_fallback` in projects.json).

`save` takes only what changed, checks all of it and writes all of it or nothing. `view` says what is in effect and what will happen
to a phase routed to a model profile whose server is off; it only reads the health cache, so opening Settings asks no server. The page
composes the sentences (they exist in two languages); here there is only data."""
import hashlib
import json

import chief
import pipelines
import prompts_kinds
from feature_checks import SUBCHECKS

PHASES = ("concept", "concept-validation", "spec", "plan", "plan-validation", "build", "review", "qa", "sanitize", "curation")
VAULT_JOBS = ("sanitize", "curation")       # they belong to no request and never run on a model profile
MAPS = ("phase_models", "phase_efforts")
KEYS = (*MAPS, "anthropic_fallback")
MAX_SHOWN = 80                       # characters shown of a value written by hand
NOT_OBJECTS = "phase_models and phase_efforts in projects.json must be objects: fix them first"


def pairs() -> list:
    """(kind, phase) of every phase a worker runs in the built-in pipelines: the exceptions that `chief.route` can ever read. Never `qa`
    (questions are routed without the type) nor the vault's jobs (they belong to no request)."""
    out = []
    for kind in prompts_kinds.KINDS:
        for step in pipelines.load(pipelines.builtin_dir() / f"{kind}.json", builtin=True).steps:
            pair = (kind, step.get("phase"))
            if step.get("type") in ("worker", "check") and pair[1] and pair not in out:
                out.append(pair)
    return out


def _pair_keys() -> list:
    return [f"{kind}:{phase}" for kind, phase in pairs()]


# ---------------------------------------------------------------- saving
def _check_model(key: str, value, keyed: bool) -> None:
    if value == "":
        if not (keyed or key == "qa"):
            raise ValueError(f"{key} cannot follow the request's model: remove the choice instead")
        return
    if not (isinstance(value, str) and value in chief.models() and chief._MODEL_OK.match(value)):
        raise ValueError("unknown model: choose one from the list")
    if key in VAULT_JOBS and value in chief.model_profiles():
        raise ValueError("the jobs of the vault cannot run on a model profile: choose a model of the menu")


def _merge(name: str, changes, stored: dict) -> dict:
    """`stored` with the changes to one of the two maps, each checked. None removes a key: a valid one, or any the file has."""
    if not isinstance(changes, dict):
        raise ValueError(NOT_OBJECTS)
    keyed = _pair_keys() if name == "phase_models" else []
    out = dict(stored)
    for key, value in changes.items():
        if not (key in PHASES or key in keyed or (value is None and key in stored)):
            raise ValueError(f"unknown phase: {key[:MAX_SHOWN]}")
        if value is None:
            out.pop(key, None)
            continue
        if name == "phase_models":
            _check_model(key, value, key in keyed)
        elif value not in chief.EFFORTS:
            raise ValueError(f"unknown effort: {str(value)[:MAX_SHOWN]}")
        out[key] = value
    return out


def _confirmation(items: list, changes: dict, cfg: dict) -> dict:
    """What the user has to accept: how many waiting phases end up where. `expect` stands for exactly these phases and changes."""
    profiles, groups = chief.model_profiles(), {}
    for x in items:
        wait = not x["unknown"] and x["to"] is False
        model = x["to"] or ""
        g = groups.setdefault((model, wait, x["unknown"]), {
            "model": model, "n": 0, "anthropic": not wait and not x["unknown"] and model not in profiles, "wait": wait, "unknown": x["unknown"]})
        g["n"] += 1
    text = json.dumps([sorted(items, key=lambda x: x["id"]), changes], sort_keys=True, ensure_ascii=False)
    return {"n": len(items), "to": list(groups.values()), "fallback": chief.anthropic_fallback(cfg),
            "expect": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]}


def save(body: dict, effect=None) -> dict:
    """Save the changes in `body` ({phase_models: {key: model|None}, phase_efforts: {phase: effort|None}, anthropic_fallback, expect}).
    One bad value refuses them all (ValueError). `effect(before, after)` lists the waiting phases whose destination changes
    (`Features.queue_effect`): with any, nothing is written until `expect` says the user saw exactly that."""
    for key in body:
        if key not in (*KEYS, "expect"):
            raise ValueError(f"unknown field: {str(key)[:MAX_SHOWN]}")
    changes = {k: body[k] for k in KEYS if k in body and body[k] != {}}
    if not changes:
        raise ValueError("nothing to save")
    if "anthropic_fallback" in changes and not isinstance(changes["anthropic_fallback"], bool):
        raise ValueError("anthropic_fallback must be true or false")
    with chief.config_edit() as fresh:
        if any(not isinstance(fresh.get(name, {}), dict) for name in MAPS):
            raise ValueError(NOT_OBJECTS)
        new = {**fresh, **changes, **{name: _merge(name, changes[name], fresh.get(name, {})) for name in MAPS if name in changes}}
        after = {**{k: v for k, v in chief.CFG.items() if k not in KEYS}, **{k: new[k] for k in KEYS if k in new}}
        items = effect(chief.CFG, after) if effect else []
        if items:
            confirm = _confirmation(items, changes, after)
            if body.get("expect") != confirm["expect"]:
                return {"saved": False, "confirm": confirm}
        chief._write_config(new)
        chief.CFG = after
    return {"saved": True}


# ---------------------------------------------------------------- what the section shows
def _shown(value) -> str:
    return (value if isinstance(value, str) else str(value))[:MAX_SHOWN]


def _model_state(key: str, stored: dict, keyed: bool = False) -> tuple:
    """(value to show, state) of one entry of `phase_models`, as `chief.route` understands it."""
    if key not in stored:
        return "", "default"
    value = stored[key]
    if value == "":
        return "", "follow" if keyed or key == "qa" else "default"
    if not (isinstance(value, str) and chief._MODEL_OK.match(value)):
        return _shown(value), "invalid"
    if key in VAULT_JOBS and value in chief.model_profiles():
        return value, "noprofile"
    return value, "menu" if value in chief.models() else "offmenu"


def _warning(phase: str, model: str, state: str) -> "dict | None":
    """What will happen to `phase`, routed to `model`, because of servers that are off (or that nobody has asked lately)."""
    if state != "menu" or model not in chief.model_profiles():
        return None
    target, down, unknown = chief.walk_chain(model, chief.CFG, chief.profile_cached)
    out = {"state": "unknown" if unknown else "down", "down": down, "unknown": unknown, "to": "", "effect": ""}
    if unknown:
        return out
    if target in chief.model_profiles():
        return {**out, "state": "moved", "to": target} if down else None
    if target is False:
        return {**out, "effect": "refuse" if phase == "qa" else "skip" if phase in SUBCHECKS else "wait"}
    return {**out, "effect": "runs", "to": target}


def _row(phase: str, models: dict, efforts: dict) -> dict:
    model, state = _model_state(phase, models)
    effort = efforts.get(phase, "")
    effort_state = "default" if effort == "" else "ok" if effort in chief.EFFORTS else "invalid"
    return {"phase": phase, "model": model, "model_state": state, "effort": _shown(effort), "effort_state": effort_state,
            "warn": _warning(phase, model, state)}


def _exception(key: str, models: dict) -> dict:
    kind, phase = key.split(":", 1)
    model, state = _model_state(key, models, keyed=True)
    return {"key": key, "kind": kind, "phase": phase, "model": model, "model_state": state, "warn": _warning(phase, model, state)}


def view() -> dict:
    """The section «Models» of Settings, from the configuration in effect."""
    models, efforts = (chief.config_map(name) for name in MAPS)
    profiles, keyed = list(chief.model_profiles()), _pair_keys()
    dead = [{"map": name, "key": key, "value": _shown(value)} for name, stored, known in
            (("phase_models", models, (*PHASES, *keyed)), ("phase_efforts", efforts, PHASES)) for key, value in stored.items() if key not in known]
    return {"rows": [_row(p, models, efforts) for p in PHASES if p not in VAULT_JOBS or chief.vault_enabled()],
            "exceptions": [_exception(k, models) for k in keyed if k in models], "dead": dead,
            "models": [m for m in chief.models() if m not in profiles], "profiles": profiles, "efforts": list(chief.EFFORTS),
            "pairs": [list(p) for p in pairs()], "anthropic_fallback": chief.anthropic_fallback()}
