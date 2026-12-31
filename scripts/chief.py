#!/usr/bin/env python3
"""Personal Chief of Staff: project registry, status, workers. Standard library only.

  python scripts/chief.py doctor                  # check the dependencies
  python scripts/chief.py costs [--project P] [--json]   # estimated AI cost
  python scripts/chief.py session [end]           # the open work session
  python scripts/chief.py plan                    # plan usage (5-hour, 7-day) and how to connect it
  python scripts/chief.py accounts [link <name>]  # the Claude accounts, their limits, and sharing one configuration
  python scripts/chief.py home                    # where the application and your data live
  python scripts/chief.py projects
  python scripts/chief.py status [project]
  python scripts/chief.py dispatch <project> --task "..." [--dry-run] [--model M]
  python scripts/chief.py workers
  python scripts/chief.py requests [--all]        # the pipeline's requests (asks the running dashboard server)
  python scripts/chief.py approve <request>       # approve the phase a request is waiting on
  python scripts/chief.py revise <request> --comment "..."
  python scripts/chief.py ask <request> "question"
  python scripts/chief.py cancel <request>
  python scripts/chief.py archify install <folder>   # the audited copy of Archify, for the projects' code analysis
"""
import argparse
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import accountlink
import accounts
import accountstate
import archify
import apierror
import atomicio
import bgservice
import control
import finish
import workerask
import home
import masking
import migrations
import planusage
import profilerules
import trust
import report
import usage
import workerlog
import worksession

ROOT = home.APP_ROOT                  # the application's folder: code only
HOME = home.default_home()            # the user's data: configuration, state, backups (see home.py)
CFG = home.read_config(HOME)          # reading never writes; home.ensure() creates and migrates the data at start-up
VAULT = Path(CFG["vault"])
STATE = home.state_dir(HOME)


def work_sessions() -> "worksession.WorkSessions":
    """The store of work sessions in the current data folder."""
    return worksession.WorkSessions(STATE / "work_sessions.json")


def vault_enabled() -> bool:
    """Is there a vault to use? It is optional: without one the Chief works the same, minus the notes and the curation."""
    return str(VAULT) not in ("", ".") and VAULT.is_dir()
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ACTIVE = ("working", "running", "blocked", "idle", "waiting")  # session open
BUSY = ("working", "running")  # working right now

# The vault is an Obsidian-style knowledge base. Its conventions (folders, frontmatter keys, draft status) depend on
# `vault_language` in projects.json ("en" by default; "pt" for a Portuguese vault).
VAULT_LANG = "pt" if str(CFG.get("vault_language", "en")).lower().startswith("pt") else "en"
VAULT_SCHEMA = {
    "en": {"hub_dirs": ("Projects", "Areas"), "domain": "domain", "readme": "README.md", "review_dir": "_review",
           "fm": {"project": "project", "kind": "type", "decision": "decision", "status": "status", "draft": "draft", "date": "date"},
           "name": "English", "project_kind": "project"},
    "pt": {"hub_dirs": ("Projetos", "Areas"), "domain": "dominio", "readme": "LEIA-ME.md", "review_dir": "_revisao",
           "fm": {"project": "projeto", "kind": "tipo", "decision": "decisao", "status": "estado", "draft": "rascunho", "date": "data"},
           "name": "Portuguese (European)", "project_kind": "projeto"},
}
SCHEMA = VAULT_SCHEMA[VAULT_LANG]
DRAFT_TEXTS = {
    "en": {"added": "The user put the folder `{stored}` {what}.\nNo vault note yet: create the project hub (domain and stack to be confirmed).\n",
           "title": "project added to Chief",
           "in_chief": "in the Chief's projects (cloned from {url})",
           "via_dashboard": "into the Chief's projects (dashboard: «+ Add project»)",
           "created": "in the Chief's projects (a new empty repository created from the dashboard, no remote yet)",
           "archived": "{label} “{title}” (request `{fid}`); copy in the repo at `{where}`. Promote to the project hub: decision, scope and acceptance criteria.\n\n",
           "labels": {"concept": "Approved concept", "spec": "Approved spec", "plan": "Approved plan", "analysis": "Approved analysis"},
           "fallback": "project"},
    "pt": {"added": "O utilizador pôs a pasta `{stored}` {what}.\nAinda sem nota no vault: criar o hub do projeto (domínio e stack a confirmar).\n",
           "title": "projeto adicionado ao Chief",
           "in_chief": "nos projetos do Chief (clonado de {url})",
           "via_dashboard": "aos projetos do Chief (dashboard: «+ Adicionar projeto»)",
           "created": "nos projetos do Chief (repositório novo e vazio criado no dashboard, ainda sem remoto)",
           "archived": "{label} «{title}» (pedido `{fid}`); cópia no repo em `{where}`. Promover para o hub do projeto: decisão, âmbito e critérios de aceitação.\n\n",
           "labels": {"concept": "Conceito aprovado", "spec": "Spec aprovada", "plan": "Plano aprovado", "analysis": "Análise aprovada"},
           "fallback": "projeto"},
}
DRAFT_TEXT = DRAFT_TEXTS[VAULT_LANG]

PREAMBLE_NO_VAULT = """You were launched by the personal Chief of Staff to work on the project "{name}" ({cwd}).
Rules (mandatory):
1. Before starting, read the repo's README and CLAUDE.md, if they exist.
2. Work only inside {cwd}. Do not push, do not delete branches or files you did not create, do not touch secrets (.env, keys, tokens) and do not print them.
3. If you need a decision from the user, stop and write the question in your final result instead of guessing.
4. Do not create notes or files outside what the task asks for: your final message is the record.
5. Your last message starts with [DONE], [BLOCKED] or [QUESTION] and summarises in 5 lines.
6. If you find follow-up work that deserves its own request (for example a commit or a pull request after an analysis), you may SUGGEST it: python "{chief}/scripts/proposals.py" add --project "{name}" --kind <feature|fix|maintenance|analysis|ship> --title "..." --desc "..." --by "{worker}". It only creates a card on the dashboard that the user accepts or dismisses; you cannot start work with it. Describe what and why; never put secrets in it.
7. {testslot_rule}

## Task
{task}
"""

PREAMBLE = """You were launched by the personal Chief of Staff to work on the project "{name}" ({cwd}).
Rules (mandatory):
1. Before starting, read the project's note in the vault ({hub}) and the repo's CLAUDE.md, if they exist.
2. Work only inside {cwd}. Do not push, do not delete branches or files you did not create, do not touch secrets (.env, keys, tokens) and do not print them.
3. If you need a decision from the user, stop and write the question in your final result instead of guessing.
4. At the end, create ONE note in {vault}/inbox/ named 'YYYY-MM-DD {name} - <subject>.md' (format in {vault}/inbox/{readme}) with what you did, what you decided and what is missing. Write the note in {note_lang}.
5. Your last message starts with [DONE], [BLOCKED] or [QUESTION] and summarises in 5 lines.
6. If you find follow-up work that deserves its own request (for example a commit or a pull request after an analysis), you may SUGGEST it: python "{chief}/scripts/proposals.py" add --project "{name}" --kind <feature|fix|maintenance|analysis|ship> --title "..." --desc "..." --by "{worker}". It only creates a card on the dashboard that the user accepts or dismisses; you cannot start work with it. Describe what and why; never put secrets in it.
7. {testslot_rule}

## Task
{task}
"""


# A diagram's worker (the request type `document`): it starts in its request's folder, not in the project's.
DOCUMENT_PREAMBLE = """You were launched by the personal Chief of Staff to draw a diagram of the project "{name}".
Rules (mandatory):
1. Work only inside {cwd}, where you started. The project's code is in `source/`: read it, never change it.
2. Do not push, do not delete branches or files you did not create, do not read or touch secrets (.env, keys, tokens) and do not print them.
3. If you need a decision from the user, write the question as the task says instead of guessing.
4. Run only the commands the task gives you. Do not create notes or files outside what the task asks for.
5. Your last message starts with [DONE], [BLOCKED] or [QUESTION] and summarises in 5 lines.

## Task
{task}
"""


def slug(s):
    """Lowercase letters, digits and hyphens; accented letters keep their base letter («configuráveis» -> «configuraveis»)."""
    plain = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def norm(p):
    return str(Path(p)).replace("\\", "/").rstrip("/").lower()


def hubs():
    out = []
    if not vault_enabled():
        return out
    for folder in SCHEMA["hub_dirs"]:
        for f in (VAULT / folder).glob("*.md"):
            t = f.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"^local:\s*(.+?)\s*$", t, re.M)
            d = re.search(rf"^{SCHEMA['domain']}:\s*(\w+)", t, re.M)
            if m:
                out.append({"name": f.stem, "local": norm(m.group(1).split(" (")[0].strip('" ')),
                            "domain": d[1] if d else "", "file": str(f)})
    return out


def load_projects():
    paths = []
    for r in CFG["roots"]:
        if not Path(r).is_dir():          # an unplugged drive or a renamed folder: its projects are not there, the others are
            continue
        for d in sorted(Path(r).iterdir()):
            if d.is_dir() and d.name not in CFG["ignore"]:
                paths.append(d)
    paths += [Path(x) for x in CFG["extras"] if Path(x).is_dir()]
    hs = sorted(hubs(), key=lambda h: -len(h["local"]))
    projs = []
    for p in paths:
        n = norm(p)
        hub = next((h for h in hs if n == h["local"] or h["local"].startswith(n + "/") or n.startswith(h["local"] + "/")), None)
        name = hub["name"] if hub else p.name
        hub_domain = hub["domain"] if hub else ""
        domain = (CFG.get("domains") or {}).get(name) or hub_domain
        projs.append({"name": name, "slug": slug(name), "path": str(p), "domain": domain, "hub_domain": hub_domain,
                      "hub": hub["file"] if hub else None})
    return visible_projects(projs, CFG.get("hide_domains", []))


def visible_projects(projs, hide_domains):
    """Drop projects in hidden domains (projects.json -> hide_domains): they are not shown and get no workers."""
    hidden = {d.lower() for d in hide_domains}
    return [p for p in projs if (p.get("domain") or "").lower() not in hidden]


SENSITIVE_DIRS = (".ssh", ".aws", ".gnupg", ".kube")
SENSITIVE_PARTS = tuple(str(x).lower() for x in CFG.get("sensitive_paths", []))   # extra folder-name fragments never accepted as projects


def _covered_paths():
    """Folders that already are projects: direct children of the roots (minus ignored ones) and the extras."""
    out = []
    for r in CFG["roots"]:
        if Path(r).is_dir():
            out += [norm(d) for d in Path(r).iterdir() if d.is_dir() and d.name not in CFG["ignore"]]
    return out + [norm(x) for x in CFG["extras"]]


def _inside(child, parent) -> bool:
    c, p = norm(child), norm(parent)
    return c == p or c.startswith(p + "/")


def check_new_project_path(raw) -> Path:
    """Validate the path of a new project; return the resolved folder or raise ValueError (a user-facing message)."""
    text = raw.strip().strip('"').strip("'").strip() if isinstance(raw, str) else ""
    if not text or len(text) > 400 or "\x00" in text:
        raise ValueError("give the full path of the folder")
    if not Path(text).is_absolute():
        raise ValueError("the path must be absolute (e.g. D:/Projects/my-repo)")
    path = Path(text)
    if not path.is_dir():
        raise ValueError("that folder does not exist (or is not a folder)")
    path = path.resolve()
    if len(path.parts) <= 1:
        raise ValueError("a drive root is not accepted")
    low = norm(path)
    if path.name.lower() in SENSITIVE_DIRS or any(x in low for x in SENSITIVE_PARTS):
        raise ValueError("sensitive folder (keys, secrets or personal documents): not adding it")
    if _inside(path, VAULT):
        raise ValueError("this is the Vault (or inside it): knowledge lives there, it is not a project")
    if _inside(path, ROOT) or _inside(path, HOME):
        raise ValueError("this is the Chief (or inside it): the Chief does not launch workers in it")
    for r in CFG["roots"]:
        if norm(path.parent) == norm(r) and path.name in CFG["ignore"]:
            raise ValueError("this folder is in the ignore list (projects.json): remove it from there first if you want it")
    for c in _covered_paths():
        if low == c:
            raise ValueError("it already appears as a project")
        if low.startswith(c + "/"):
            raise ValueError("it is already part of an existing project")
    return path


CONFIG_LOCK_WAIT_S = 5.0
CONFIG_BUSY = "projects.json is being changed by another process: try again"


@contextmanager
def config_edit():
    """Hold projects.json while it is read, changed and written: gives the file's content as it is now (the example's when there is no
    file yet). The caller writes it (`_write_config`) and updates `CFG` inside the `with`. Raises ValueError, with nothing changed,
    when the file cannot be read or is held by someone else. Not reentrant; whoever also needs the requests' lock takes that first."""
    with ExitStack() as held:
        try:
            held.enter_context(atomicio.locked(home.config_path(HOME), wait_s=CONFIG_LOCK_WAIT_S))
        except TimeoutError as e:
            raise ValueError(CONFIG_BUSY) from e
        fresh = home.read_strict(HOME)
        yield home.read_config(HOME) if fresh is None else fresh


def _write_config(cfg: dict) -> None:
    """projects.json (in the home) with one key per line, LF line endings, written atomically."""
    body = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in cfg.items())
    atomicio.write_text(home.config_path(HOME), "{\n" + body + "\n}\n")


def draft_header(project: str, day: str) -> str:
    """Frontmatter of a draft in the vault inbox, using the vault's conventions (see VAULT_SCHEMA)."""
    fm = SCHEMA["fm"]
    return (f'---\n{fm["project"]}: "[[{project}]]"\n{fm["kind"]}: {fm["decision"]}\n{fm["status"]}: {fm["draft"]}\n'
            f'{fm["date"]}: {day}\n---\n')


def _draft_note(path: Path, stored: str, what: str) -> None:
    """Inbox draft asking for the project hub (an extra: failing must not break the registration)."""
    if not vault_enabled():
        return
    safe = re.sub(r'[<>:"/\\|?*]', "", path.name).strip() or DRAFT_TEXT["fallback"]
    day = f"{datetime.now():%Y-%m-%d}"
    note = VAULT / "inbox" / f"{day} {safe} - {DRAFT_TEXT['title']}.md"
    text = draft_header(safe, day) + DRAFT_TEXT["added"].format(stored=stored, what=what)
    try:
        if not note.exists():
            note.write_text(text, encoding="utf-8", newline="\n")
    except OSError:
        pass


CLONE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
CLONE_TIMEOUT = 300
_CLONE_URL = re.compile(r"https://([a-z0-9.-]+)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", re.I)


_SSH_URL = re.compile(r"git@([a-z0-9.-]+):([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?", re.I)
DOMAIN_RE = re.compile(r"^[a-zà-ú0-9][a-zà-ú0-9 _-]{0,29}$")


DEFAULT_MODELS = profilerules.DEFAULT_MODELS


EFFORTS = ("low", "medium", "high", "xhigh", "max")      # what `claude --effort` accepts
DEFAULT_PHASE_MODELS = {"qa": "sonnet"}                  # read-only questions are cheap work; a request's own model or `phase_models` outrank this
_MODEL_OK = profilerules.MODEL_OK


def config_map(key: str, cfg: "dict | None" = None) -> dict:
    """The section `key` of a configuration (by default the one in effect); anything that is not an object counts as empty."""
    value = (CFG if cfg is None else cfg).get(key)
    return value if isinstance(value, dict) else {}


def route(phase: str, request_model: str = "", kind: str = "", cfg: "dict | None" = None) -> tuple:
    """(model, effort) for a worker doing `phase` of a request; None means "whatever Claude Code uses".

    Model: `phase_models["<kind>:<phase>"]` (e.g. "feature:build": only the implementations) then `phase_models[phase]` win (for a
    pipeline step, after the step's own model: `route_step`), then the model chosen for the request, then a built-in default (only
    read-only questions: Sonnet). A phase set to "" in `phase_models` follows the request. Effort: `phase_efforts[phase]`, else
    Claude Code's own default. Invalid values are ignored, never passed to the command line. `cfg`: a configuration to ask about
    instead of the one in effect (`CFG` is never swapped for it: a worker could be launched meanwhile)."""
    pm, pe = config_map("phase_models", cfg), config_map("phase_efforts", cfg)
    ok = lambda m: bool(m) and isinstance(m, str) and bool(_MODEL_OK.match(m))   # noqa: E731
    keyed = f"{kind}:{phase}"
    if kind and keyed in pm and (ok(pm[keyed]) or pm[keyed] == ""):          # "" follows the request, as for a plain phase
        model = pm[keyed] or (request_model if ok(request_model) else None)
        return model, (pe.get(phase) if pe.get(phase) in EFFORTS else None)
    model = next((m for m in (pm.get(phase), request_model, None if phase in pm else DEFAULT_PHASE_MODELS.get(phase)) if ok(m)), None)
    return model, (pe.get(phase) if pe.get(phase) in EFFORTS else None)


# Permission rules handed to `claude --allowedTools / --disallowedTools` for the phases that must run git commands a background worker
# cannot ask about. Keyed "<kind>:<stage>"; `phase_tools` in projects.json replaces an entry (an empty list switches it off). They are
# narrow and only exist in those phases: the commit phase of «ship», and its publication phase, which starts only after the user's click.
# Claude Code's own `settings.json` is never touched.
DEFAULT_PHASE_TOOLS = {
    "ship:build": {"allow": ["Bash(git add:*)", "Bash(git commit:*)", "Bash(git switch -c:*)", "Bash(git checkout -b:*)"],
                   "deny": ["Bash(git push:*)", "Bash(git remote add:*)", "Bash(git remote set-url:*)", "Bash(git config:*)",
                            "Bash(git reset --hard:*)", "Bash(git commit --amend:*)", "Bash(git commit*--amend*)"]},
    "ship:review": {"allow": ["Bash(git push -u:*)", "Bash(gh pr create:*)"],
                    "deny": ["Bash(git push*--force*)", "Bash(git push*-f *)", "Bash(git push*--delete*)", "Bash(git push*--mirror*)",
                             "Bash(git push*+*)", "Bash(git remote add:*)", "Bash(git remote set-url:*)", "Bash(git config:*)",
                             "Bash(gh pr merge:*)", "Bash(gh auth:*)"]},
}
# Denied to EVERY worker, whatever its phase and whatever `phase_tools` says: the preamble's «do not push» as a rule and not only
# as a sentence. A plain `git push` is denied too, unless the phase was explicitly allowed one (the publication of «ship»).
DIAGRAM_COMMANDS = ("guide", "draft", "build")


def diagram_command() -> str:
    """How a diagram's worker calls Archify: always through the Chief's own command, which takes a request and never a path. The very
    same text is in its prompt and in its permission rules."""
    return f'"{Path(sys.executable).as_posix()}" "{(ROOT / "scripts" / "archify.py").as_posix()}" --home "{Path(HOME).as_posix()}"'


def default_tools(key: str) -> "dict | None":
    """The built-in permission rules of `<kind>:<phase>`, or None. The diagram's are made on the spot: they name the data folder."""
    if key == "document:build":
        return {"allow": [f"Bash({diagram_command()} {c}:*)" for c in DIAGRAM_COMMANDS]}
    return DEFAULT_PHASE_TOOLS.get(key)


def diagram_rules_ok() -> bool:
    """Can the paths of this machine be written as permission rules? One that cannot is dropped, and the worker would wait for a click."""
    return all(_TOOL_OK.match(rule) for rule in default_tools("document:build")["allow"])


FIXED_DENY = ("Bash(git push*--force*)", "Bash(git push*-f *)", "Bash(git push*--delete*)", "Bash(git push*--mirror*)",
              "Bash(git remote add:*)", "Bash(git remote set-url:*)", "Bash(gh pr merge:*)", "Bash(gh auth:*)")
NO_PUSH = "Bash(git push:*)"


def fixed_deny(allow=(), deny=()) -> list:
    """The deny rules a worker really gets: its phase's own, then the fixed ones (and no push at all unless it was allowed one)."""
    may_push = any(isinstance(a, str) and a.startswith("Bash(git push") for a in allow)
    out = []
    for rule in [*deny, *FIXED_DENY, *(() if may_push else (NO_PUSH,))]:
        if rule not in out:
            out.append(rule)
    return out


_TOOL_OK = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\([^\n,]{1,200}\))?$")
MAX_TOOL_RULES = 24


def _tool_list(v) -> list:
    return [x for x in v if isinstance(x, str) and _TOOL_OK.match(x)][:MAX_TOOL_RULES] if isinstance(v, list) else []


def tools_for(kind: str, stage: str) -> tuple:
    """(allow, deny) permission rules for a worker doing `stage` of a request of `kind`: the entry in `phase_tools` of projects.json
    (`{"ship:review": {"allow": [...], "deny": [...]}}`) or the built-in default. Invalid rules are dropped, never passed on."""
    key = f"{kind}:{stage}"
    cfg = CFG.get("phase_tools")
    entry = cfg[key] if isinstance(cfg, dict) and isinstance(cfg.get(key), dict) else default_tools(key) or {}
    return _tool_list(entry.get("allow")), _tool_list(entry.get("deny"))


def route_step(step: dict, request_model: str = "", kind: str = "", cfg: "dict | None" = None) -> tuple:
    """(model, effort) for a worker doing a pipeline step. Model: the step's own `model` (the pipeline is the more specific
    default), then `phase_models` ("<kind>:<phase>", then the phase), then the request's model, then the built-in default.
    Effort: `phase_efforts` wins, then the step's own `effort`. (A choice made on the request itself wins over all of this:
    `Features._route_for`.) `cfg` as in `route`."""
    phase = step.get("phase", step.get("id", ""))
    model, effort = route(phase, request_model, kind, cfg)
    if step.get("model") and _MODEL_OK.match(str(step["model"])):
        model = step["model"]
    if config_map("phase_efforts", cfg).get(phase) not in EFFORTS and step.get("effort") in EFFORTS:
        effort = step["effort"]
    return model, effort


PHASE_LABELS = {"concept": "Concept", "concept-validation": "Concept validation", "spec": "Spec", "plan": "Plan",
                "plan-validation": "Plan validation", "build": "Implementation", "review": "Review"}


def phase_defaults(steps: list, kind: str) -> list:
    """The phases of a pipeline that run a worker, each once, with the model it runs on by default and where that comes from:
    `pipeline` (the step), `config` (`phase_models`) or `claude` (Claude Code's own default). What «+ New request» offers."""
    pm = CFG.get("phase_models") if isinstance(CFG.get("phase_models"), dict) else {}
    rows, seen = [], set()
    for step in steps:
        phase = step.get("phase")
        if step.get("type") not in ("worker", "check") or not phase or phase in seen:
            continue
        seen.add(phase)
        model = route_step(step, "", kind)[0] or ""
        if step.get("model") and _MODEL_OK.match(str(step["model"])):
            source = "pipeline"
        elif model and (pm.get(f"{kind}:{phase}") or pm.get(phase)):
            source = "config"
        else:
            source = "claude" if not model else "config"
        rows.append({"phase": phase, "label": PHASE_LABELS.get(phase, step.get("label") or phase), "model": model, "source": source})
    return rows


def tools_for_step(step: dict, kind: str = "") -> tuple:
    """(allow, deny) permission rules for a pipeline step: the user's `phase_tools` entry or the built-in default for `<kind>:<phase>`,
    else the step's own `permissions`; the pipeline engine's fixed denials (force-push, merging, `gh auth`) are always added."""
    import engine
    phase = step.get("phase", step.get("id", ""))
    key = f"{kind}:{phase}"
    cfg = CFG.get("phase_tools")
    if (isinstance(cfg, dict) and isinstance(cfg.get(key), dict)) or default_tools(key) is not None:
        allow, deny = tools_for(kind, phase)
    else:
        allow, deny = engine.effective_permissions(step)
        allow, deny = _tool_list(allow), _tool_list(deny)
    deny = list(deny) + [d for d in engine.FIXED_DENY if d not in deny]
    return allow, deny


def models() -> list:
    """Models offered in the dashboard (`models` in projects.json, then the model profiles). The empty choice always means
    "whatever Claude Code uses"."""
    out = list(CFG.get("models") or DEFAULT_MODELS)
    return out + [name for name in model_profiles() if name not in out]


def model_profiles() -> dict:
    """`model_profiles` in projects.json: models reached through another endpoint (a gateway, a local model), each
    {"settings": <Claude Code settings file>, "local": bool, "max_running": int}. A worker on a profile is started with
    `claude --settings <file>` instead of `--model`; the file (which holds the endpoint) is never read by the Chief,
    even when it wrote it (`profiles.py`).
    `local`: it costs nothing (tokens are still counted). `max_running`: at most that many of its workers at once, the others
    wait. Invalid entries are dropped (`profilerules.read_entry` says why, for Settings)."""
    read = ((name, profilerules.read_entry(name, p)[0]) for name, p in config_map("model_profiles").items())
    return {name: clean for name, clean in read if clean is not None}


# A worker on a profile runs in `acceptEdits`: the auto mode's checks need a Claude model (Claude Code refuses them on any other from
# 2027-02-16). It may run commands, and the risk hook (`risk_plugin`) asks the user about the dangerous ones. The steps that publish or
# promote get neither: they run only the commands they were given, also when `phase_tools` switched their rules off.
PROFILE_MODE = "acceptEdits"
PROFILE_ALLOW = ("Bash", "WebFetch", "WebSearch")
OWN_COMMAND_STEPS = ("ship:build", "ship:review", "release:review", "document:build")
PROFILE_DENY = ("Read(//**/.env)", "Read(~/.ssh/**)")
MIN_PROFILE_CLAUDE = (2, 1, 314)           # from here on a failing hook refuses, and the hooks on Bash also see the Monitor tool's commands


def profile_file_rule(path) -> "str | None":
    """The rule that keeps a worker from reading a profile's settings file; None when the path cannot be written as a rule."""
    text = str(path)
    drive = re.match(r"([A-Za-z]):[\\/]", text)
    if drive:                                  # Claude Code writes C:\x as //c/x
        text = "/" + drive[1].lower() + text[2:].replace("\\", "/")
    rule = f"Read(/{text})"
    return rule if not re.search(r"[\n,*?\[\]!()\\]", text) and _TOOL_OK.match(rule) else None


def profile_deny() -> list:
    """What no worker on a profile may read: secrets, and the settings file of every profile (it may hold a key)."""
    own = (profile_file_rule(p["settings"]) for p in model_profiles().values())
    return [*PROFILE_DENY, *(r for r in own if r)]


REVIEW_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


def scope_check(project: str) -> bool:
    """`scope_check` in projects.json: is a new request of this project compared with its earlier open requests first? Off unless the
    list names the project; `true` turns it on for every project."""
    chosen = CFG.get("scope_check")
    return chosen is True or (isinstance(chosen, list) and project in chosen)


def _until_clean(key: str, severity: str, rounds: int) -> "tuple | None":
    """(severity, rounds) of one of the two «until clean» settings of projects.json; None when it is off."""
    cfg = CFG.get(key)
    cfg = cfg if isinstance(cfg, dict) else {}
    sev = str(cfg.get("severity", severity)).strip().upper()
    if sev in ("OFF", "NONE", ""):
        return None
    if sev not in REVIEW_SEVERITIES:
        sev = severity
    n = cfg.get("max_rounds", rounds)
    n = n if isinstance(n, int) and not isinstance(n, bool) else rounds
    n = min(n, 10)
    return (sev, n) if n > 0 else None


def validation_polish() -> "tuple | None":
    """`validation_until_clean` in projects.json: which findings of the independent validation of a CONCEPT or a PLAN send it back by
    themselves, and how many times (default HIGH, 1). The others are shown to the user, who decides, and are told to the next phase."""
    return _until_clean("validation_until_clean", "HIGH", 1)


def review_polish() -> "tuple | None":
    """`review_until_clean` in projects.json: a review that passes but still lists findings at or above `severity` sends them
    back to the implementer by itself, up to `max_rounds` times, before the user is asked (default MEDIUM, 3; at most 10).
    `"severity": "off"` or 0 rounds turns it off."""
    return _until_clean("review_until_clean", "MEDIUM", 3)


def profile_slots(model) -> "int | None":
    """How many workers of the profile `model` may run at once; None when it is not a profile or has no limit."""
    p = model_profiles().get(model) if isinstance(model, str) else None
    return p["max_running"] if p else None


# A profile's `health` URL says whether its server is on: a plain GET, any HTTP answer (a 401 included) is "up"; refused, timed
# out or unresolvable is "down". Results are kept HEALTH_TTL_S per URL. `fallback` names the profile to use when it is down ("" =
# Anthropic: the request's own model or Claude Code's default). A busy profile is never a reason to switch: its phases wait.
_HEALTH_URL_OK = profilerules.HEALTH_URL_OK
HEALTH_TIMEOUT_S = 3.0
HEALTH_TTL_S = 30
MAX_CHAIN = 5
_HEALTH: dict = {}                      # url -> (checked at, up)
_HEALTH_LOCK = threading.Lock()


_GATEWAY_DOWN = (502, 503, 504)          # what a proxy or gateway answers for a server behind it that is down


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                                    # a redirect is an answer from this server: never follow it elsewhere


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)   # no proxy: it would answer for a dead server


def _answer_code(url: str, timeout: float) -> "int | None":
    """The HTTP status `url` answers with, or None without an answer."""
    try:
        with _OPENER.open(urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return None                                    # refused, timed out (socket.timeout is an OSError), bad address, not HTTP


def answer_is_up(code: "int | None") -> bool:
    """It answered: a 401 or 404 still means the server is there."""
    return code is not None and code not in _GATEWAY_DOWN


def _probe_once(url: str, timeout: float) -> bool:
    return answer_is_up(_answer_code(url, timeout))


def _deadline(ask, url: str, timeout: float):
    """`ask(url, timeout)`, or None when it takes longer. The deadline is hard: it runs in its own thread, so a name lookup that hangs
    (which urllib's timeout does not bound) ends too."""
    out = []
    t = threading.Thread(target=lambda: out.append(ask(url, timeout)), daemon=True)
    t.start()
    t.join(timeout + 0.5)
    return out[0] if out else None


def _probe(url: str, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    """Whether a server answers `url` within `timeout` seconds (no credentials, no proxy, no redirects followed)."""
    return bool(_deadline(_probe_once, url, timeout))


def _probe_code(url: str, timeout: float = HEALTH_TIMEOUT_S) -> "int | None":
    """The same question, answered with the HTTP status: Settings shows it when a profile is saved."""
    return _deadline(_answer_code, url, timeout)


def profile_up(name: str) -> bool:
    """Whether the profile `name` can take work now: True without a `health` URL, else its probe (cached HEALTH_TTL_S)."""
    url = (model_profiles().get(name) or {}).get("health")
    if not url:
        return True
    now = time.time()
    with _HEALTH_LOCK:
        hit = _HEALTH.get(url)
        if hit and now - hit[0] < HEALTH_TTL_S:
            return hit[1]
    up = _probe(url)
    with _HEALTH_LOCK:
        _HEALTH[url] = (time.time(), up)
    return up


def profile_cached(name: str) -> "bool | None":
    """What `profile_up` would say without asking anybody: True without a `health` URL, the cached result while it is fresh, None
    when there is none. For screens and forecasts; a launch always uses `profile_up`."""
    url = (model_profiles().get(name) or {}).get("health")
    if not url:
        return True
    with _HEALTH_LOCK:
        hit = _HEALTH.get(url)
    return hit[1] if hit and time.time() - hit[0] < HEALTH_TTL_S else None


def refresh_health() -> None:
    """Probe, in parallel, every profile `health` URL whose result is older than half its life. The server's ticker calls it
    outside any lock, so resolving a launch only reads the cache (a cold cache still probes once, at most HEALTH_TIMEOUT_S)."""
    now = time.time()
    with _HEALTH_LOCK:
        urls = {p["health"] for p in model_profiles().values() if p.get("health")
                and now - _HEALTH.get(p["health"], (0, False))[0] >= HEALTH_TTL_S / 2}
    if not urls:
        return
    with ThreadPoolExecutor(max_workers=min(len(urls), 4)) as pool:
        results = dict(zip(urls, pool.map(_probe, urls)))
    with _HEALTH_LOCK:
        for url, up in results.items():
            _HEALTH[url] = (time.time(), up)


def anthropic_fallback(cfg: "dict | None" = None) -> bool:
    """`anthropic_fallback` in projects.json (default true): whether a phase routed to a profile whose whole chain is down may
    run on Anthropic. False: it waits until a profile of its chain answers (Anthropic only runs the phases routed to it)."""
    return (CFG if cfg is None else cfg).get("anthropic_fallback") is not False


def walk_chain(model, cfg, up) -> tuple:
    """(target, profiles skipped as down, profile with no answer) for a model: the one walk of a `fallback` chain, used to launch
    (`resolve_profile`) and to say beforehand what would happen. `up(name)` answers True, False or None (not known): on None the walk
    stops there and the target, None, means nothing."""
    profiles = model_profiles()
    if not (isinstance(model, str) and model in profiles):
        return model, [], ""
    skipped, name = [], model
    while name in profiles and name not in skipped and len(skipped) < MAX_CHAIN:
        answer = up(name)
        if answer is None:
            return None, skipped, name
        if answer:
            return name, skipped, ""
        skipped.append(name)
        name = profiles[name].get("fallback", "")
    if not anthropic_fallback(cfg):
        return False, skipped, ""
    if name and name not in profiles and name in models():   # a model of the menu (e.g. "sonnet") ends the chain on itself
        return name, skipped, ""
    return "", skipped, ""


def resolve_profile(model, cfg: "dict | None" = None, up=None) -> tuple:
    """(model to launch, profiles skipped because they are down). A model that is not a profile comes back unchanged. For a
    profile, the first of its `fallback` chain that is up; "" when none is (Anthropic), also when a down profile has no fallback,
    names an unknown profile or the chain loops or grows past MAX_CHAIN. With `anthropic_fallback` off, the chain never ends on
    Anthropic (neither "" nor a model of the menu): the model is False, meaning «no model can take it now: wait». `cfg` and `up`
    (default `profile_up`) are for forecasts; with an `up` that may not know, the caller must notice its None itself: here the model
    is then None too."""
    target, skipped, _ = walk_chain(model, cfg, up or profile_up)
    return target, skipped


def clone_hosts() -> list:
    return list(CFG.get("clone_hosts") or CLONE_HOSTS)


def clean_domain(raw) -> str:
    """A project's category (domain): lowercase letters, digits, spaces and hyphens; empty = the vault's own."""
    text = raw.strip().lower() if isinstance(raw, str) else ""
    if text and not DOMAIN_RE.match(text):
        raise ValueError("invalid category: use letters, numbers, spaces or hyphens (max. 30)")
    return text


def _store_domain(name: str, domain: str) -> None:
    global CFG
    with config_edit() as fresh:
        domains = {**(fresh.get("domains") or {}), name: domain}
        _write_config({**fresh, "domains": domains})
        CFG = {**CFG, "domains": domains}


def parse_clone_url(raw) -> tuple[str, str]:
    """Validate a clone URL: https or git@host:owner/repo, allowed host, no credentials. Return (clean url, folder name)."""
    text = raw.strip() if isinstance(raw, str) else ""
    m, ssh = _CLONE_URL.fullmatch(text), False
    if not m:
        m, ssh = _SSH_URL.fullmatch(text), True
    if not m:
        raise ValueError("invalid URL: use https://github.com/owner/repo or git@github.com:owner/repo (no credentials or parameters)")
    host, owner, repo = m.group(1).lower(), m.group(2), m.group(3)
    if host not in clone_hosts():
        raise ValueError("I only clone from " + ", ".join(clone_hosts()))
    if owner.startswith(".") or repo.startswith(".") or repo.lower().endswith(".git"):
        raise ValueError("invalid repo name")
    return (f"git@{host}:{owner}/{repo}" if ssh else f"https://{host}/{owner}/{repo}"), repo


def clone_project(raw, domain=None) -> dict:
    """Clone a repo (public, or private if git already has a login) into the first projects root and leave a draft in the inbox.

    Never asks for or stores credentials and never pushes; the category is optional."""
    url, name = parse_clone_url(raw)
    domain = clean_domain(domain)
    home.read_strict(HOME)                   # an unreadable projects.json could not keep the category: refused before anything is made
    dest = Path(CFG["roots"][0]) / name
    if name in CFG["ignore"]:
        raise ValueError("that name is in the ignore list (projects.json)")
    if dest.exists():
        raise ValueError(f"the folder {dest.as_posix()} already exists: if it is the same repo, use «Add project» with that path")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
    cmd = ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always",
           "-c", "core.symlinks=false",
           "clone", "--no-recurse-submodules", "--", url, str(dest)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=CLONE_TIMEOUT, env=env, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        shutil.rmtree(dest, ignore_errors=True)
        raise ValueError("the clone took too long and was cancelled") from None
    except OSError as e:
        raise ValueError(f"could not run git: {e}") from e
    if r.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        raise ValueError("the clone failed (private repo without login, missing repo, or no network; for private repos log in once with “gh auth login”): "
                         + (r.stderr.strip().splitlines() or ["no detail"])[-1][:200])
    _draft_note(dest, dest.as_posix(), DRAFT_TEXT["in_chief"].format(url=url))
    p = next(p for p in load_projects() if norm(p["path"]) == norm(dest))
    if domain:
        _store_domain(p["name"], domain)
        p = next(p for p in load_projects() if norm(p["path"]) == norm(dest))
    return p


def add_project(raw, domain=None, remote=None) -> dict:
    """Add an existing folder to the projects (extras in projects.json) and leave a draft in the vault inbox.

    A remote, if given and the folder is a git repo, is set as the origin (local git config only); a non-git folder skips it."""
    global CFG
    path = check_new_project_path(raw)
    domain = clean_domain(domain)
    stored = str(path).replace("\\", "/")
    with config_edit() as fresh:
        _write_config({**fresh, "extras": [*fresh.get("extras", []), stored]})
        CFG = {**CFG, "extras": [*CFG["extras"], stored]}
    _draft_note(path, stored, DRAFT_TEXT["via_dashboard"])
    p = next(p for p in load_projects() if norm(p["path"]) == norm(path))
    if remote:
        import settings as _settings
        if not (Path(path) / ".git").exists():
            pass                                      # not a git repo: the remote is skipped, set later on the page
        else:
            _settings.set_remote(p["name"], remote)   # invalid URL still raises ValueError
    if domain:
        _store_domain(p["name"], domain)
        p = next(p for p in load_projects() if norm(p["path"]) == norm(path))
    return p


NEW_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9_-])?$")   # no trailing dot: Windows drops it
_CREATE_LOCK = threading.Lock()
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
GIT_INIT_TIMEOUT = 30


def check_new_project_name(raw) -> str:
    """Validate the folder name of a project to create; return it trimmed or raise ValueError (a user-facing message)."""
    name = raw.strip() if isinstance(raw, str) else ""
    if not NEW_NAME_RE.match(name) or name.lower().endswith(".git") or name.split(".")[0].lower() in WINDOWS_RESERVED:
        raise ValueError("invalid name: use letters, numbers, dots, hyphens or underscores (max. 64), starting with a letter or number")
    if name.lower() in {str(x).lower() for x in CFG["ignore"]}:
        raise ValueError("that name is in the ignore list (projects.json)")
    if name.lower() in SENSITIVE_DIRS or any(x in name.lower() for x in SENSITIVE_PARTS):
        raise ValueError("sensitive name (keys, secrets or personal documents): not creating it")
    return name


def create_project(raw, domain=None) -> dict:
    """Create a new, empty git repo (branch main, a one-line README, no commit, no remote) in the first projects root.

    Inside a root it is listed by itself; a draft in the inbox asks for the project hub. Nothing is pushed or created elsewhere."""
    name = check_new_project_name(raw)
    domain = clean_domain(domain)
    home.read_strict(HOME)                   # as in clone_project
    roots = CFG.get("roots") or []
    if not roots or not Path(roots[0]).is_dir():
        raise ValueError("the first projects folder in Settings does not exist on this machine: fix it there first")
    root = Path(roots[0])
    dest = root / name
    exists = ValueError(f"the folder {dest.as_posix()} already exists: use «Add project» if it is the one you want")
    with _CREATE_LOCK:
        if any(d.name.lower() == name.lower() for d in root.iterdir()):
            raise exists
        try:
            dest.mkdir()                     # outside the clean-up below: a folder that was already there is never removed
        except FileExistsError:
            raise exists from None
        except OSError as e:
            raise ValueError(f"could not create the repository: {e}") from e
        _init_new_repo(dest, name)
    _draft_note(dest, dest.as_posix(), DRAFT_TEXT["created"])
    p = next((p for p in load_projects() if norm(p["path"]) == norm(dest)), None)
    if p is None:
        raise ValueError(f"could not create the repository: {dest.as_posix()} was created but is not listed as a project")
    if domain:
        _store_domain(p["name"], domain)
        p = next(p for p in load_projects() if norm(p["path"]) == norm(dest))
    return p


def _init_new_repo(dest: Path, name: str) -> None:
    """git init (branch main) and a README in a folder create_project has just made; on failure that folder is removed."""
    try:
        r = subprocess.run(["git", "init", "-q", "--initial-branch=main", str(dest)], capture_output=True, text=True,
                           timeout=GIT_INIT_TIMEOUT, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            detail = ((r.stderr or "").strip().splitlines() or ["no detail"])[-1][:200]
            raise ValueError(f"git init failed: {detail}")
        (dest / "README.md").write_text(f"# {name}\n", encoding="utf-8", newline="\n")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        shutil.rmtree(dest, ignore_errors=True)
        raise e if isinstance(e, ValueError) else ValueError(f"could not create the repository: {e}") from e


class ProjectNotFound(LookupError):
    """No project, or more than one, answers to a name."""


def lookup(name, projs):
    """The one project a name means (its name, its folder name, or a unique part of either). Raises ProjectNotFound."""
    s = slug(name)
    exact = [p for p in projs if p["slug"] == s or slug(Path(p["path"]).name) == s]
    cand = exact or [p for p in projs if s in p["slug"] or s in slug(Path(p["path"]).name)]
    if len(cand) != 1:
        raise ProjectNotFound(f"project '{name}' " + ("is ambiguous: " + ", ".join(p["name"] for p in cand) if cand else "not found"))
    return cand[0]


def find(name, projs):
    """`lookup` for the command line: an unknown project ends the command. Code that a server runs uses `lookup`."""
    try:
        return lookup(name, projs)
    except ProjectNotFound as e:
        sys.exit(str(e))


def git(path, *args):
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=15,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def git_info(path):
    if git(path, "rev-parse", "--is-inside-work-tree") != "true":
        return {"git": False}
    st = git(path, "--no-optional-locks", "status", "--porcelain") or ""   # background polling must not take .git/index.lock
    last = git(path, "log", "-1", "--format=%cs|%s") or "|"
    ahead = git(path, "rev-list", "--count", "@{u}..HEAD")
    return {"git": True, "branch": git(path, "branch", "--show-current") or "?",
            "dirty": len([ln for ln in st.splitlines() if ln.strip()]),
            "last_date": last.split("|")[0], "last_msg": last.split("|", 1)[1][:70],
            "ahead": int(ahead) if ahead and ahead.isdigit() else None}


def inbox_notes():
    if not vault_enabled():
        return []
    d = VAULT / "inbox"
    return [f for f in d.glob("*.md") if f.name != SCHEMA["readme"]] if d.is_dir() else []


# ---- the user's Claude accounts (`accounts` in projects.json): every `claude` command runs in the folder of one of them ----
def _claude(cmd: list, account: "dict | None", utc: bool = False, **kw):
    """Run a `claude` command on an account. Without accounts nothing is passed: the command inherits the environment, as always.
    `utc`: the times it prints are in UTC."""
    own = accounts.env(account, os.environ)
    if utc:
        own = {**(own or os.environ), "TZ": "UTC"}
    return subprocess.run(cmd, creationflags=NO_WINDOW, **({} if own is None else {"env": own}), **kw)


def _accounts() -> list:
    return accounts.load(CFG)


ACCOUNTS = accountstate.AccountState(_accounts, lambda: load_workers(), lambda name: account_view(name), _claude)


def accounts_status(fresh: bool = False) -> list:
    """[{"name", "blocked_until", "logged_out"}] of every configured account, in order of preference."""
    return ACCOUNTS.status(fresh)


def pick_account() -> "dict | None":
    return ACCOUNTS.pick()


def launch_account() -> "dict | None":
    """The account a worker starts on. RuntimeError when only one kept for the user (`max_week_percent`) is left."""
    account = pick_account()
    if account and account["name"] in ACCOUNTS.reserved():
        raise RuntimeError(f"the rest of the week of «{account['name']}» is kept for you and no other account can work")
    return account


def can_launch(model=None) -> bool:
    """Could a worker of this model start now, or is only an account kept for the user left?"""
    account = None if model in model_profiles() else pick_account()
    return account is None or account["name"] not in ACCOUNTS.reserved()


def leave_account(worker_id: str) -> "str | None":
    """The account this worker has to go on in, because the rest of the week of its own is kept for the user; else None."""
    return ACCOUNTS.leave(worker_id)


def account_free() -> bool:
    """Is there an account that can work now? False without accounts: then only the reset of a limit is waited for."""
    return ACCOUNTS.free() is not None


def other_account(worker_id: str) -> "str | None":
    return ACCOUNTS.other(worker_id)


def login_lost(worker_id: str) -> bool:
    return ACCOUNTS.lost_login(worker_id)


def account_of(worker_id: str) -> "dict | None":
    """The account a worker was launched on. One recorded without it (from before, or on a model profile): the normal account."""
    w = next((x for x in load_workers() if x.get("id") == worker_id), None) or {}
    return ACCOUNTS.named(w.get("account"))


def _ready_account(cmd: list, cwd, account: "dict | None") -> None:
    """Before a launch on an account with a folder of its own: the folders of this launch the user already trusts are trusted there too."""
    if not account or not account["config_dir"]:
        return
    folders = [cwd, *(cmd[i + 1] for i, x in enumerate(cmd[:-1]) if x == "--add-dir")]
    try:
        trust.mirror(folders, trust.config_path(), account["config_dir"] / ".claude.json")
    except trust.TrustError as e:                    # the launch itself then says what is missing
        print(f"[accounts] {account['name']}: {e}", file=sys.stderr)


def _agents_of(account: "dict | None"):
    """One account's background sessions, or None if claude could not be queried."""
    try:
        r = _claude(["claude", "agents", "--json", "--all"], account, capture_output=True, text=True, timeout=30, encoding="utf-8")
        return [s for s in json.loads(r.stdout) if s.get("kind") == "background"]
    except Exception:
        return None


_LAST_AGENTS = {}          # account name -> (when, its last list)


def _agents_or_last(account: dict):
    """An account's sessions; while it does not answer, its last list plus what was launched on it since (taken as working), so that its
    trouble does not stop the requests of the other account. None when it has never answered."""
    listed, last = _agents_of(account), _LAST_AGENTS.get(account["name"])
    if listed is not None:
        _LAST_AGENTS[account["name"]] = (datetime.now().isoformat(timespec="seconds"), listed)
        return listed
    if last is None:
        return None
    known = {s.get("id") for s in last[1]}
    return last[1] + [{"id": w["id"], "kind": "background", "state": "working"} for w in load_workers()
                      if w.get("id") not in known and str(w.get("resumed_at") or w.get("started") or "") >= last[0] and ACCOUNTS.named(w.get("account"))["name"] == account["name"]]


def sessions_checked():
    """Background sessions of every account, or None if claude could not be queried."""
    accs = _accounts()
    if len(accs) < 2:
        return _agents_of(accs[0] if accs else None)
    with ThreadPoolExecutor(max_workers=len(accs)) as pool:
        lists = list(pool.map(_agents_or_last, accs))
    if any(x is None for x in lists):
        return None
    # A session that went on in another account is still listed, stopped, in the one it left: only the account on its record counts.
    home = {w.get("id"): ACCOUNTS.named(w.get("account"))["name"] for w in load_workers()}
    return [s for a, x in zip(accs, lists) for s in x if home.get(s.get("id"), a["name"]) == a["name"]]


def sessions():
    return sessions_checked() or []


def has_background_work(s: dict) -> bool:
    """Has this session's main thread stopped while a background sub-agent it started still runs? (`session_state` calls it `idle`.)"""
    return s.get("state") in BUSY and s.get("status") == "idle"


def session_state(s: dict) -> str:
    """The state of a background session as the Chief understands it. Claude Code can report `state: working` for a session whose main
    thread has stopped (`status: idle`) because a background sub-agent it started is still running: the worker's result is already
    written, and waiting for the sub-agent would hold the request for as long as it lives. That is `idle` here, which is what a
    session left open after its work is. A session without a `state` falls back to its `status`."""
    st = s.get("state")
    if has_background_work(s):
        return "idle"
    return st if st is not None else {"busy": "working", "idle": "idle"}.get(s.get("status"), "finished")


def load_workers():
    try:
        return json.loads((STATE / "workers.json").read_text(encoding="utf-8"))
    except Exception:
        return []


def full_state(live_list=None, with_git=True):
    projs = load_projects()
    notes = inbox_notes()
    live = {s["id"]: s for s in (sessions() if live_list is None else live_list)}
    workers = load_workers()
    for w in workers:
        s = live.get(w["id"])
        w["state"] = session_state(s) if s else "finished"
        if s and w["state"] == "blocked":          # what it is waiting for (a permission, an answer), for the dashboard's alert
            w["waiting_for"] = " ".join(str(s.get("waitingFor") or "").split())[:160]
    if with_git:
        with ThreadPoolExecutor(max_workers=8) as pool:
            infos = list(pool.map(lambda q: git_info(q["path"]), projs))
        for p, info in zip(projs, infos):
            p.update(info)
            p["inbox"] = sum(1 for n in notes if slug(p["name"]) in slug(n.stem))
            p["workers"] = sum(1 for w in workers if w["project"] == p["name"] and w["state"] in ACTIVE)
    return {"projects": projs, "workers": workers[::-1][:500], "inbox": sorted(n.name for n in notes)[::-1],
            "updated": datetime.now().strftime("%H:%M:%S")}


MIN_PYTHON = (3, 10)
PROVIDER_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


def _first_line(cmd: list) -> str | None:
    """First line printed by a command, or None if it is missing or fails."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (r.stdout or r.stderr or "").strip()
    return text.splitlines()[0] if r.returncode == 0 and text else None


def doctor_checks() -> list:
    """Everything the Chief needs from the machine. Each check: {level: ok|warn|fail, name, detail, hint}.

    `fail` = required and missing; `warn` = optional and missing. Only reads; never installs or changes anything."""
    out = []

    def add(level, name, detail, hint=""):
        out.append({"level": level, "name": name, "detail": detail, "hint": hint})

    v = sys.version_info
    add("ok" if (v.major, v.minor) >= MIN_PYTHON else "fail", "Python", f"{v.major}.{v.minor}.{v.micro}",
        "" if (v.major, v.minor) >= MIN_PYTHON else f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required: https://www.python.org/downloads/")
    git_v = _first_line(["git", "--version"]) if shutil.which("git") else None
    add("ok" if git_v else "fail", "git", git_v or "not found", "" if git_v else "Required (worktrees and commits): https://git-scm.com/downloads")
    claude_v = _first_line(["claude", "--version"]) if shutil.which("claude") else None
    if not claude_v:
        add("fail", "Claude Code", "not found", "Required: every worker is a `claude --bg` session. Install it: https://code.claude.com/docs")
    else:
        help_text = ""
        try:
            help_text = subprocess.run(["claude", "--help"], capture_output=True, text=True, timeout=20, encoding="utf-8",
                                       errors="replace", creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            pass
        bg = "--bg" in help_text
        add("ok" if bg else "fail", "Claude Code", claude_v + ("" if bg else " (no background sessions: `--bg` is missing)"),
            "" if bg else "Update Claude Code to a version that supports `claude --bg`.")
    _doctor_profiles(add, claude_v)
    used = [k for k in PROVIDER_ENV if os.environ.get(k)]
    add("ok", "Model / provider", ("set in the environment: " + ", ".join(used)) if used else
        "Claude Code's own configuration (nothing overridden in the environment)",
        "Workers use whatever model and provider your Claude Code is configured for; `models` in projects.json only fills the dashboard's menu.")
    gh_v = _first_line(["gh", "--version"]) if shutil.which("gh") else None
    add("ok" if gh_v else "warn", "GitHub CLI (gh)", gh_v or "not found",
        "" if gh_v else "Optional (cloning private repos, showing the GitHub account): https://cli.github.com")
    node_v = _first_line(["node", "--version"]) if shutil.which("node") else None
    add("ok" if node_v else "warn", "Node.js", node_v or "not found", "" if node_v else "Optional: running the tests and the code analysis: https://nodejs.org")
    why = archify.problem(HOME)
    bad = why in (archify.MISSING, archify.CHANGED)          # without Node it is the line above that says so
    add("warn" if bad else "ok", "Archify", why.split(":")[0] if bad else f"{archify.VERSION} (the pinned copy)",
        "Optional, for the code analysis on a project's page: python scripts/chief.py archify install <folder of the audited copy>" if bad else "")
    browser = archify.chrome()
    add("ok" if browser else "warn", "Chrome (diagrams)", browser or "not found",
        "" if browser else "Optional, only for diagrams: the code analysis works without it. Install Chrome, or set CHROME_PATH.")
    try:
        import pytest  # noqa: F401
        add("ok", "pytest", "installed")
    except ImportError:
        add("warn", "pytest", "not installed", "Optional, only for running the tests: pip install pytest")
    add("ok", "Data folder", f"{HOME} (schema {home.schema_version(HOME)})")
    add("ok" if CFG.get("roots") else "warn", "Projects folders", ", ".join(CFG.get("roots") or []) or "none configured yet",
        "" if CFG.get("roots") else "Add one in the dashboard's Settings (or `roots` in projects.json).")
    if not CFG.get("vault"):
        add("ok", "Vault", "none (optional): the Chief works without one")
    elif VAULT.is_dir():
        add("ok", "Vault", CFG["vault"])
        if not trust.is_trusted(VAULT):       # `claude --bg --add-dir <vault>` is refused otherwise: the automatic curation cannot start
            add("warn", "Vault trusted by Claude Code", f"{VAULT} is not in Claude Code's trusted folders",
                "The curation cannot start until it is: use «Trust this folder» in the dashboard, or run `claude` once in that folder and accept the prompt.")
    else:
        add("warn", "Vault", f"{CFG['vault']} (folder not found)", "Fix the path in Settings, or leave it empty to work without a vault.")
    out += accounts_checks()
    _doctor_installs(add)
    if worker_settings_problems():
        add("warn", "Worker settings", "not used: " + ", ".join(worker_settings_problems()), "In projects.json, `worker_settings` takes: " + ", ".join(WORKER_SETTINGS))
    return out


def accounts_checks() -> list:
    """What `doctor` says of the Claude accounts (nothing without `accounts`)."""
    out = []

    def add(level, detail, hint=""):
        out.append({"level": level, "name": "Claude account", "detail": detail, "hint": hint})
    if accounts.problem(CFG):
        add("warn", f"`accounts` in projects.json is not used: {accounts.problem(CFG)}", "Fix it: until then every worker runs on the normal account.")
    states = accounts_status()
    for a, s in zip(_accounts(), states):
        folder = a["config_dir"]
        enter = f"CLAUDE_CONFIG_DIR={folder} claude" if folder else "claude"
        add("warn" if s["logged_out"] else "ok", f"{a['name']}: {'logged out' if s['logged_out'] else 'logged in'}",
            f"Run `{enter}` and log in (/login)." if s["logged_out"] else "")
        lacks = accountlink.missing(usage.claude_dir(), folder) if folder else []
        if lacks:
            add("warn", f"{a['name']} does not share: {', '.join(lacks)}"
                + (" (the limits and costs of its workers are not seen)" if "projects" in lacks else ""),
                f"Run `python scripts/chief.py accounts link \"{a['name']}\"`.")
    return out


def _doctor_profiles(add, claude_v: "str | None") -> None:
    """What makes the workers of model profiles less protected than they should be (nothing without profiles)."""
    found = model_profiles()
    if not found:
        return
    version = re.search(r"(\d+)\.(\d+)\.(\d+)", claude_v or "")
    if claude_v and (not version or tuple(map(int, version.groups())) < MIN_PROFILE_CLAUDE):
        add("warn", "Model profiles", f"Claude Code {claude_v} is older than {'.'.join(map(str, MIN_PROFILE_CLAUDE))}: "
            "the risky commands of a profile's worker may run without asking", "Update Claude Code.")
    for name, p in found.items():
        if profile_file_rule(p["settings"]) is None:
            add("warn", "Model profiles", f"«{name}»: its settings file is not protected from its workers ({p['settings']})",
                "Move it to a path without commas, brackets or wildcards.")


def _doctor_installs(add) -> None:
    """One warning per project that «Install on this server» can install and has no `verify` of its own."""
    import install
    cfg, unreadable = install.read_config(HOME)     # read now, as an install does: CFG may be older than a hand edit
    if unreadable:
        add("warn", "Install verification", unreadable, "Until it is fixed, «Install» is refused.")
        return
    for p in load_projects():
        path = p.get("path")
        if not path or not (Path(path) / ".git").exists():
            continue
        entry, err = install.config_for(cfg, p["name"])
        check = f"Install verification: {p['name']}"
        kind = install.effective(path, entry, err)["verification"]
        if err:
            add("warn", check, err, "Until it is fixed, «Install» is refused.")
        elif kind == "default":
            add("warn", check, "only the default one (its services stay up; it does not prove that the application answers)",
                _verify_hint(cfg, p["name"]))
        elif kind == "none":
            add("warn", check, "none: the Chief does not know whether the service started", _verify_hint(cfg, p["name"]))


def _verify_hint(cfg: dict, project: str) -> str:
    """Where to write the `verify`. A second "install" key, or a second entry of the project, would silently replace the first."""
    import install
    section, name = cfg.get("install"), json.dumps(project)
    if not isinstance(section, dict):
        return f'Add to projects.json: "install": {{{name}: {{{install.VERIFY_EXAMPLE}}}}}'
    if project not in section:
        return f'Add inside "install" in projects.json: {name}: {{{install.VERIFY_EXAMPLE}}}'
    return f"Add to its install entry in projects.json: {install.VERIFY_EXAMPLE}"


def cmd_doctor(_):
    marks = {"ok": "[ ok ]", "warn": "[ -- ]", "fail": "[FAIL]"}
    checks = doctor_checks()
    print("Chief of Staff: environment check\n")
    for c in checks:
        print(f"{marks[c['level']]} {c['name']}: {c['detail']}")
        if c["hint"]:
            print(f"         {c['hint']}")
    failed = [c["name"] for c in checks if c["level"] == "fail"]
    print("\n" + ("Something required is missing: " + ", ".join(failed) if failed else "Ready. Start the dashboard with: python app/server.py"))
    if failed:
        sys.exit(1)


_NOTICES = planusage.NoticeCache()


def worker_limit(worker_id: str):
    """The usage-limit notice currently stopping a worker (read from the end of its Claude Code log), or None."""
    w = next((x for x in load_workers() if x.get("id") == worker_id), None)
    return _NOTICES.notice(usage.find_transcript(worker_id, w.get("cwd", ""))) if w else None


_API_ERRORS = planusage.NoticeCache(apierror.tail_error)


def worker_api_error(worker_id: str):
    """The API error a worker's session stopped at (`apierror.tail_error`, read from the end of its Claude Code log), or None."""
    w = next((x for x in load_workers() if x.get("id") == worker_id), None)
    return _API_ERRORS.notice(usage.find_transcript(worker_id, w.get("cwd", ""))) if w else None


_LAST_WORDS = workerlog.LastMessages()


def worker_last_message(worker_id: str):
    """{mark, text} of the last thing a worker said ([DONE], [BLOCKED], [QUESTION] or cut off), from the end of its log; None if unknown."""
    w = next((x for x in load_workers() if x.get("id") == worker_id), None)
    return _LAST_WORDS.get(usage.find_transcript(worker_id, w.get("cwd", ""))) if w else None


def request_branches(project_path) -> set:
    """The request branches the project's repo still has."""
    return finish.request_branches(project_path)


def request_finish(project_path, work, request_id: str) -> dict:
    """What a finished request left in the project's repo, and the commands that merge it (shown to the user, never run)."""
    st = finish.status(project_path, work, finish.branch_of(request_id))
    import integrate
    return {**st, "unpushed": st["merged"] and integrate.unpushed(project_path, st["into"], st["branch"]),
            "commands": finish.merge_commands(project_path, st["branch"], st["into"]) if st["exists"] and not st["merged"] else []}


def request_diff(work):
    return finish.diff_summary(work)


def request_change_warnings(work, diff) -> list:
    """Warnings about the change under review (size, sensitive paths) from the user's `review_limits` and `protected_paths`."""
    import changecheck
    protected = changecheck.globs(CFG.get("protected_paths"))
    return changecheck.warnings(diff, finish.changed_files(work) if protected else [], changecheck.limits(CFG.get("review_limits")), protected)


def integrate_request(project_path, work, branch: str, expect=None) -> dict:
    """Without `expect`: the plan to integrate a request's branch (reads only). With it (the user confirmed that plan): do it."""
    import integrate
    if expect is None:
        return integrate.plan(project_path, work, branch, secret_paths=secret_paths)
    return integrate.run(project_path, work, branch, expect, secret_paths=secret_paths)


def cleanup_request(project_path, work, branch: str, force: bool = False) -> tuple:
    return finish.remove(project_path, work, branch, force)


def reconcile_workers(projects: list) -> int:
    """A worker is filed under its project's name; when the project is renamed (its vault note is created or renamed), the
    workers launched in that folder follow it, so the project's history and costs stay together. Returns how many changed."""
    by_path = {norm(p["path"]): p["name"] for p in projects if p.get("path")}
    with _LAUNCH_LOCK, atomicio.locked(STATE / "workers.json"):
        workers, changed = load_workers(), 0
        for w in workers:
            name = by_path.get(norm(w["cwd"])) if w.get("cwd") and w.get("project") != CURATION_PROJECT else None
            if name and name != w.get("project"):
                w["project"] = name
                changed += 1
        if changed:
            _save_workers(workers)
    return changed


def account_view(name: str) -> dict:
    """One account's percentages (the file from before there were accounts is not read: nobody knows whose numbers it has)."""
    return planusage.view(STATE / accounts.usage_file(name))


USAGE_TIMEOUT_S = 60


def refresh_usage() -> None:
    """Ask Claude Code itself for each account's percentages (`/usage`: no model is called, no token used). Background workers have no
    status line, so an account that only works for the Chief would never have numbers. No answer keeps the last ones."""
    for account in _accounts():
        try:
            r = _claude(["claude", "-p", "/usage", "--output-format", "json", "--no-session-persistence", "--settings", '{"disableAllHooks":true}'], account, utc=True, cwd=str(STATE),
                        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=USAGE_TIMEOUT_S)
            payload = planusage.parse_usage(json.loads(r.stdout).get("result"))
        except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
            continue
        if payload:
            planusage.record_statusline(payload, STATE / accounts.usage_file(account["name"]))


def attach_commands(worker_ids) -> dict:
    """{worker id: command} to open the session of a worker that runs on an account with its own folder: a plain `claude attach` only
    finds the sessions of the normal account."""
    out = {}
    for w in load_workers():
        account = ACCOUNTS.named(w.get("account")) if w.get("id") in worker_ids else None
        if account and account["config_dir"]:
            folder = f"$env:CLAUDE_CONFIG_DIR='{account['config_dir']}';" if os.name == "nt" else f"CLAUDE_CONFIG_DIR={shlex.quote(str(account['config_dir']))}"
            out[w["id"]] = f"{folder} claude attach {w['id']}"
    return out


def _statusline_file(name: "str | None") -> "Path | None":
    """Where this status line's numbers go: with accounts, the file of the account named, else of the one whose folder is in use."""
    accs = _accounts()
    if not accs:
        return None if name else STATE / planusage.STATUS_FILE
    account = next((a for a in accs if a["name"] == name), None) if name else accounts.by_folder(accs, os.environ.get("CLAUDE_CONFIG_DIR"))
    return STATE / accounts.usage_file(account["name"]) if account else None


def plan_view() -> dict:
    """The allowance of the account in use; with accounts configured, also every account's state (`accounts`)."""
    states = accounts_status()
    if not states:
        return planusage.view(STATE / planusage.STATUS_FILE)
    now, active, kept = datetime.now(), pick_account()["name"], {a["name"]: a.get("max_week") for a in _accounts()}
    rows = [{"name": s["name"], "active": s["name"] == active, "logged_out": s["logged_out"], "reserved": s["reserved"], "max_week": kept.get(s["name"]),
             "blocked_in_s": max(0, int((s["blocked_until"] - now).total_seconds())) if s["blocked_until"] else None, **account_view(s["name"])}
            for s in states]
    return {**account_view(active), "accounts": rows}


def plan_setup() -> dict:
    """What to add to ~/.claude/settings.json so Claude Code feeds the plan percentages to the Chief. The Chief never edits that file."""
    script = (ROOT / "scripts" / "chief.py").as_posix()
    python = Path(sys.executable).as_posix()
    return {"snippet": {"statusLine": {"type": "command", "command": f'"{python}" "{script}" statusline'}},
            "file": "~/.claude/settings.json",
            "note": "If you already have a statusLine command, keep it: append --then \"<your command>\" and it still runs first."}


def _read_features() -> list:
    try:
        return json.loads((STATE / "features.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _cost_report() -> dict:
    """Measure the workers' logs now and build the sessions-and-costs report."""
    ledger = usage.Ledger(STATE / "usage.json")
    ledger.refresh(load_workers(), CFG.get("prices"), model_profiles())
    data = ledger.load()
    return report.build(work_sessions(), data, _read_features(), load_workers(), CFG.get("prices"), report.plan_summary(data, plan_view()))


def cmd_costs(a):
    rep = _cost_report()
    if a.project:
        t = usage.aggregate(usage.Ledger(STATE / "usage.json").load(), project=a.project)
        rep = {"project": a.project, "cost_usd": t["cost_usd"], "tokens": t["tokens"], "by_model": t["by_model"], "workers": t["workers"]}
    print(json.dumps(rep, indent=1) if a.json else (report.render_text(rep) if "current" in rep else
          f"{a.project}: {report.money(rep['cost_usd'])} over {rep['workers']} workers\n" + "\n".join(
              f"    {m:34} {report.money(v['cost_usd']):>10}" for m, v in sorted(rep["by_model"].items(), key=lambda kv: -kv[1]["cost_usd"]))))


def cmd_statusline(a):
    """The command Claude Code runs as its status line: save the plan percentages it is given and print them. Never fails."""
    raw, target = "", None
    try:
        target = _statusline_file(a.account)
        raw = sys.stdin.read()
        if target:
            planusage.record_statusline(json.loads(raw), target)
    except Exception:  # noqa: BLE001 - a status line must never break the user's session
        pass
    shown = ""
    if a.then:
        try:
            # `--then` is the user's own status-line command (they wrote it into settings.json): trusted on purpose, run through the shell
            shown = subprocess.run(a.then, shell=True, input=raw, capture_output=True, text=True, timeout=10, encoding="utf-8",
                                   errors="replace", creationflags=NO_WINDOW).stdout.strip()  # nosec B602
        except (OSError, subprocess.SubprocessError):
            shown = ""
    try:
        text = planusage.statusline_text(planusage.view(target)) if target else ""
    except Exception:  # noqa: BLE001
        text = ""
    print(" ".join(x for x in (shown, text) if x))


def _account_line(a: dict) -> str:
    ends = f"resets in {report.duration(a['blocked_in_s'])}" if a["blocked_in_s"] is not None else ""
    state = "logged out" if a["logged_out"] else f"kept for you from {a['max_week']}% of the week, {ends}" if a.get("reserved") else \
        f"at the limit, {ends}" if ends else "can work"
    return f"{a['name']}: {state}" + (" (in use)" if a["active"] else "") + ("" if a["connected"] else ", no numbers yet")


ACCOUNTS_HELP = """One Claude account: the one Claude Code is logged in to. To use a second one when the first reaches its limit, add to projects.json:

  "accounts": [{"name": "Account 1"}, {"name": "Account 2", "config_dir": "~/.claude-2"}]

then run `python scripts/chief.py accounts link "Account 2"`, log in there once (CLAUDE_CONFIG_DIR=~/.claude-2 claude) and restart the dashboard."""


def cmd_accounts(a):
    """List the accounts and their state, or link one to the first one's configuration."""
    if accounts.problem(CFG):
        sys.exit(f"`accounts` in projects.json is not used: {accounts.problem(CFG)}")
    if a.action == "link":
        account = next((x for x in _accounts() if x["name"] == a.name), None)
        if not account or not account["config_dir"]:
            sys.exit("give the name of an account with a `config_dir` in projects.json")
        out = accountlink.link(usage.claude_dir(), account["config_dir"])
        for key, text in (("linked", "linked"), ("already", "already linked"), ("kept", "left as it is, something else is there"),
                          ("failed", "this machine does not allow the link (on Windows: turn on Developer Mode)")):
            if out[key]:
                print(f"{text}: {', '.join(out[key])}")
        print(f"Log in to it yourself, once: CLAUDE_CONFIG_DIR={account['config_dir']} claude")
        return
    if not _accounts():
        print(ACCOUNTS_HELP)
        return
    for one in plan_view()["accounts"]:
        print(_account_line(one))


def cmd_plan(_):
    v, data = plan_view(), usage.Ledger(STATE / "usage.json").load()
    now = datetime.now(timezone.utc)
    if not v["connected"]:
        print("Plan usage is not connected. Add this to ~/.claude/settings.json (the Chief never edits it):\n")
        print(json.dumps(plan_setup()["snippet"], indent=2))
        print("\nThen it shows up once an interactive Claude Code session has answered, and the dashboard shows the two meters.")
    for one in v.get("accounts") or [v]:
        if one.get("name"):
            print(_account_line(one))
        for key, label in (("five_hour", "5-hour"), ("seven_day", "7-day")):
            w = one["windows"].get(key)
            if w:
                print(f"{label:7} {w['percent']:5.1f}% used" + ("  (window has reset)" if w["expired"] else f"  resets in {report.duration(w['resets_in_s'])}"))
        if one["connected"]:
            print(f"as of {report.duration(one['age_s'])} ago")
    print(f"Chief workers, estimated: last 5 hours {report.money(usage.spend_in_window(data, now - timedelta(hours=5), now))}"
          f" · last 7 days {report.money(usage.spend_in_window(data, now - timedelta(days=7), now))}")


def cmd_session(a):
    ws = work_sessions()
    cur = ws.current()
    if a.action == "end":
        if cur is None:
            sys.exit("no session is open (start the dashboard, or `python app/server.py`)")
        ledger = usage.Ledger(STATE / "usage.json")
        ledger.refresh(load_workers(), CFG.get("prices"), model_profiles())
        out = ws.end(report.totals_now(ledger.load(), cur["id"]))
        print(f"ended {out['ended']['id']}: {report.duration(out['ended']['active_s'])} active, {report.money(out['ended']['totals']['cost_usd'])} estimated")
        return
    if cur is None:
        print("no session is open: it starts with the dashboard (`python app/server.py`)")
        return
    t = usage.aggregate(_ledger_data(), session=cur["id"])
    print(f"{cur['id']}: started {cur['started']}, {report.duration(ws.active_seconds(cur))} active, {report.money(t['cost_usd'])} estimated")


def _ledger_data() -> dict:
    return usage.Ledger(STATE / "usage.json").load()


def cmd_archify(a):
    try:
        print(f"Archify {archify.VERSION} is installed in {archify.install(HOME, a.folder)}")
    except archify.ArchifyError as e:
        sys.exit(f"not installed: {e}")


def cmd_home(_):
    print(f"application: {ROOT}\nhome:        {HOME}\nconfig:      {home.config_path(HOME)}\nstate:       {STATE}\n"
          f"schema:      {home.schema_version(HOME)} (this version reads {migrations.CURRENT})")


def cmd_projects(_):
    for p in load_projects():
        print(f"{p['name']:32} {p['domain'] or '-':12} {p['path']}" + ("" if p["hub"] or not vault_enabled() else "   (no note in the vault)"))


def cmd_status(a):
    st = full_state()
    only = find(a.project, st["projects"])["slug"] if a.project else None
    for p in st["projects"]:
        if only and p["slug"] != only:
            continue
        g = f"{p['branch']} ±{p['dirty']} {p['last_date']} {p['last_msg']}" if p["git"] else "no git"
        print(f"{p['name']:30} {g}  | inbox {p['inbox']} | workers {p['workers']}")


TESTSLOT_RULE = ("Heavy test runs share this machine with other workers. Run every full test suite, Docker build/run/compose for tests, "
                 "whole-project type-check or JS test/build through the test slot, which waits for a free slot and enough memory: "
                 "{wrapper} run -- bash -c '<command>'. Run it in the foreground (or wait for it) and do not start several at once; "
                 "a single test file needs no slot. A command that skips the slot is refused.")


def testslot_wrapper() -> str:
    """How a worker calls the test slot: this Python, this Chief's script and this Chief's data folder."""
    return f'"{Path(sys.executable).as_posix()}" "{(ROOT / "scripts" / "testslot.py").as_posix()}" --home "{Path(HOME).as_posix()}"'


def testslot_hook() -> dict:
    """The PreToolUse hook that refuses heavy test runs outside a slot, as the `hooks` of a Claude Code plugin."""
    return {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": testslot_wrapper() + " guard"}]}]}


def testslot_plugin() -> Path:
    """The folder of the plugin that carries the guard. A plugin of its own, not part of `worker-plugin`: that one also goes to the
    curator, the sanitizer and the phases with their own commands, which are not guarded."""
    return workerask.write_plugin(STATE / "testslot-plugin", "chief-testslot", "Heavy test runs go through the Chief's test slot", testslot_hook())


RISK_HOOK_TIMEOUT_S = 10


def risk_hook() -> dict:
    """The PreToolUse hook that asks the user about the risky commands of a profile's worker (`riskguard.py`). A hook that fails or takes
    too long refuses the command. The dashboard's port is not here: the hook reads it at each command."""
    args = [sys.executable, ROOT / "scripts" / "riskguard.py", HOME, *([VAULT / "inbox"] if vault_enabled() else [])]
    command = " ".join(f'"{Path(a).as_posix()}"' for a in args)
    return {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": RISK_HOOK_TIMEOUT_S, "onFailure": "block"}]}]}


def risk_plugin() -> Path:
    """The folder of the plugin that carries it: a plugin, because a worker on a profile may have only one `--settings`."""
    return workerask.write_plugin(STATE / "profile-plugin", "chief-profile", "Risky commands ask the user on the Chief's dashboard", risk_hook())


# What `worker_settings` in projects.json may hold: only what a worker LOADS when it starts. Never permissions, hooks or the environment.
WORKER_SETTINGS = {"claudeMdExcludes": list, "enabledPlugins": dict, "syncClaudeAiSkills": bool, "disableBundledSkills": bool}


def worker_settings() -> dict:
    """Claude Code settings for the project workers alone (the user's own sessions and the vault jobs keep theirs). Anything else is left out."""
    got = CFG.get("worker_settings")
    return {k: v for k, v in got.items() if isinstance(v, WORKER_SETTINGS.get(k, ()))} if isinstance(got, dict) else {}


def worker_settings_problems() -> list:
    """The names in `worker_settings` that are not used, for `doctor`."""
    got = CFG.get("worker_settings")
    if got is None:
        return []
    return sorted(set(got) - set(worker_settings())) if isinstance(got, dict) else ["worker_settings"]


def build_command(p, task, mode=None, model=None, extra_dirs=(), label=None, effort=None, allow=(), deny=(), step="", cwd=None):
    """(name, command, prompt) of a worker. `mode`: the permission mode, when somebody chose one; by default `auto`, or `PROFILE_MODE` on a
    model profile. `step`: the «<type>:<phase>» it is for; it only matters on a profile.
    `cwd`: start in this folder instead of the project's (a diagram's request): its own preamble, and neither the vault nor other folders."""
    base = slug(label)[:40].strip("-") if label else ""
    prefix = base or f"cos-{p['slug']}"
    n = sum(1 for w in load_workers() if w["name"] == prefix or w["name"].startswith(prefix + "-")) + 1
    name = f"{prefix}-{n}" if not base or n > 1 else base
    preamble = DOCUMENT_PREAMBLE if cwd else PREAMBLE if vault_enabled() else PREAMBLE_NO_VAULT
    prompt = preamble.format(name=p["name"], cwd=cwd or p["path"], hub=p["hub"] or "(no note in the vault)",
                             vault=str(VAULT).replace("\\", "/"), readme=SCHEMA["readme"],
                             note_lang=SCHEMA["name"], task=task.strip(),
                             chief=str(ROOT).replace("\\", "/"), worker=name,
                             testslot_rule=TESTSLOT_RULE.format(wrapper=testslot_wrapper()))
    cmd = ["claude", "--bg", "-n", name]
    if vault_enabled() and not cwd:           # the vault is optional
        cmd += ["--add-dir", str(VAULT)]
    for d in extra_dirs:
        cmd += ["--add-dir", str(d)]
    allow = _tool_list(list(allow))
    profile = model_profiles().get(model) if model else None
    # On a profile: every command, with the risk hook. Not when the mode was chosen by hand nor when the phase has its own commands
    open_list = bool(profile and not mode and not allow and step not in OWN_COMMAND_STEPS)
    cmd += ["--permission-mode", mode or (PROFILE_MODE if profile else "auto"), "--plugin-dir", str(workerask.plugin(STATE))]     # a plugin, so a model profile keeps its only --settings
    # The test-slot guard, decided on the phase's OWN allow rules only: a phase given its own commands (publish, promote) runs them without
    # it. The list of a profile is not one of its own rules. A plugin and not --settings: a second
    # --settings makes Claude Code drop a model profile's endpoint (and run on the Anthropic login)
    if not allow:
        cmd += ["--plugin-dir", str(testslot_plugin())]
    if open_list:
        cmd += ["--plugin-dir", str(risk_plugin())]
    if profile:                                # another endpoint: its own settings file says where and with which model
        cmd += ["--settings", profile["settings"]]
    elif model:
        cmd += ["--model", model]
    if not profile and worker_settings():      # never with a profile: only ONE --settings, see above
        cmd += ["--settings", json.dumps(worker_settings())]
    if effort in EFFORTS:
        cmd += ["--effort", effort]
    deny = fixed_deny(allow, [*_tool_list(list(deny)), *(profile_deny() if profile else [])])
    allowed = PROFILE_ALLOW if open_list else allow
    if allowed:                                # one `=` argument each, then «--»: these options are variadic and must not swallow the prompt
        cmd += ["--allowedTools=" + ",".join(allowed)]
    if deny:
        cmd += ["--disallowedTools=" + ",".join(deny)]
    return name, cmd + ["--", prompt], prompt


_LAUNCH_LOCK = threading.Lock()  # unique names and lossless workers.json when several are launched at once


UNTRUSTED_HOOK = None      # set by the server: hook(path, name, kind, message) when `claude --bg` refuses a folder it does not trust


def _refused(output: str, path: str, name: str, kind: str) -> None:
    """A launch was refused because Claude Code does not trust a folder: let the dashboard raise its alert (never fails the launch)."""
    if UNTRUSTED_HOOK and trust.looks_untrusted(output):
        try:
            UNTRUSTED_HOOK(trust.path_from(output, path), name, kind, output.strip()[-300:])
        except Exception:  # noqa: BLE001 - an alert is an extra
            pass


def launch_worker(project, task, model=None, extra_dirs=(), mode=None, label=None, effort=None, allow=(), deny=(), step="", cwd=None):
    """Launch a `claude --bg` worker in the project folder (or in `cwd`) and record it in state/workers.json."""
    with _LAUNCH_LOCK:
        return _launch_worker_locked(project, task, model, extra_dirs, mode, label, effort, allow, deny, step, cwd)


REMOVED_AGAIN = "the profile «{0}» was removed: choose another model for this request, or add it again"
REMOVED_BY_HAND = "the profile «{0}» was removed: choose another model for this request, or write it again in model_profiles"


def _refuse_removed(model) -> None:
    """A profile that was removed in Settings is still named by closed requests: launched with `--model <name>` it would go to Anthropic."""
    removed = CFG.get("removed_profiles")
    if isinstance(model, str) and isinstance(removed, list) and model in removed and model not in model_profiles() and not profilerules.is_real_model(model):
        raise RuntimeError((REMOVED_AGAIN if profilerules.NAME_NEW.fullmatch(model) else REMOVED_BY_HAND).format(model))


def _launch_worker_locked(project, task, model, extra_dirs, mode, label=None, effort=None, allow=(), deny=(), step="", cwd=None):
    p = lookup(project, load_projects())
    if not task.strip():
        raise ValueError("empty task")
    _refuse_removed(model)
    profile = model_profiles().get(model) if model else None
    if profile and not Path(profile["settings"]).is_file():
        raise RuntimeError(f"model profile «{model}»: its settings file does not exist on this machine ({profile['settings']})")
    name, cmd, _ = build_command(p, task, mode, model, extra_dirs, label, effort, allow, deny, step, cwd)
    where = str(cwd or p["path"])
    account = ACCOUNTS.normal() if profile else launch_account()     # a model profile has its own endpoint: no account's allowance is used
    _ready_account(cmd, where, account)
    r = _claude(cmd, account, cwd=where, capture_output=True, text=True, encoding="utf-8", timeout=120)
    m = re.search(r"backgrounded\s*·\s*([0-9a-f]{6,})", r.stdout + r.stderr)
    if not m:
        _refused(r.stdout + r.stderr, where, p["name"], "project")
        raise RuntimeError("claude --bg did not start, or its output changed (expected «backgrounded · <id>»; "
                           "run `python scripts/chief.py doctor`): " + (r.stdout + r.stderr)[-600:])
    w = {"name": name, "id": m[1], "project": p["name"], "cwd": p["path"], "task": task.strip()[:2000],
         "started": datetime.now().isoformat(timespec="seconds"), "model": model or "default",
         "session": work_sessions().current_id()}
    if cwd:
        w["run_in"] = where                                  # `cwd` stays the project's, which says whose worker it is
    if effort in EFFORTS:
        w["effort"] = effort
    if profile:
        w["profile"] = model                                 # its cost is filed under the profile, not the gateway's model name
    elif account:
        w["account"] = account["name"]
    if _tool_list(list(allow)):
        w["allowed_tools"] = _tool_list(list(allow))       # what this worker was explicitly allowed to run, for the record
    if label and label.startswith("extraction-"):
        w["phase"] = "extraction"
    record_worker(w)
    return w


def _has_work(log) -> bool:
    """Whether a session's log has at least one reply of a real model: something worth going on from."""
    return bool(log) and bool(usage.read_messages(log))


def resume_worker(worker_id, project, prompt, model=None, extra_dirs=(), effort=None, allow=(), deny=()) -> "dict | None":
    """Go on in the session of a worker that a usage limit or an expired login stopped, under the same id, on the account that can work
    now. None when it cannot: unknown, on a model profile, nothing done yet, another model or effort now, or not confirmed ended.

    Claude Code keeps the options of a session it knows and starts a COPY if any is given; an account that never had the session
    knows none, so there they are all given again (without them it would run with the default permissions)."""
    w = next((x for x in load_workers() if x.get("id") == worker_id), None)
    if not w or w.get("profile") or model in model_profiles() or w.get("model") != (model or "default") or w.get("effort") != (effort if effort in EFFORTS else None):
        return None
    log = usage.find_transcript(worker_id, w.get("cwd", ""))
    if not _has_work(log):
        return None
    why = ACCOUNTS.stopped_by(w)                                # read before the session goes on: its log will not show it any more
    if not end_worker(worker_id):
        return None
    p, account, home = lookup(project, load_projects()), launch_account(), account_of(worker_id)
    same, where = (account or {}).get("name") == (home or {}).get("name"), w.get("run_in") or w["cwd"]
    known = same and any(s.get("id") == worker_id for s in _agents_of(account) or [])
    resume = ["--resume", Path(log).stem]
    if known:
        cmd = ["claude", "--bg", *resume, "--", prompt]
    else:
        full = build_command(p, prompt, "auto", model, () if w.get("run_in") else extra_dirs, None, effort, allow, deny, cwd=w.get("run_in"))[1]
        cmd = [*full[:2], *resume, "-n", w["name"], *full[4:-1], prompt]
        _ready_account(cmd, where, account)
    with _LAUNCH_LOCK:
        r = _claude(cmd, account, cwd=where, capture_output=True, text=True, encoding="utf-8", timeout=120)
    m = re.search(r"backgrounded\s*·\s*([0-9a-f]{6,})", r.stdout + r.stderr)
    if not m:
        return None
    back = {**w, "resumed": w.get("resumed", 0) + 1, "resumed_at": datetime.now().isoformat(timespec="seconds"),
            **({"account": account["name"]} if account else {})}
    if not same and why:
        back["left"] = [*(w.get("left") or []), {"account": home["name"], **why}]      # the account it left is still at its limit
    if m[1] != worker_id:                                    # Claude Code went on in a copy: a worker of its own
        back["id"] = m[1]
        record_worker(back)
    else:
        with atomicio.locked(STATE / "workers.json"):
            _save_workers([back if x.get("id") == worker_id else x for x in load_workers()])
    return back


def _save_workers(workers: list) -> None:
    atomicio.write_text(STATE / "workers.json", json.dumps(workers, ensure_ascii=False, indent=1))


def record_worker(w: dict) -> None:
    """Add a launched worker to state/workers.json (the server and a `chief.py dispatch` in a terminal may both do it)."""
    with atomicio.locked(STATE / "workers.json"):
        _save_workers(load_workers() + [w])


def tag_worker(worker_id: str, **fields) -> bool:
    """Attach what a worker is for (the request and the phase) so its cost can be attributed. False if it is not recorded."""
    with _LAUNCH_LOCK, atomicio.locked(STATE / "workers.json"):
        workers = load_workers()
        hit = next((w for w in workers if w.get("id") == worker_id), None)
        if hit is None:
            return False
        hit.update({k: v for k, v in fields.items() if v})
        _save_workers(workers)
        return True


def cmd_dispatch(a):
    if a.dry_run:
        p = find(a.project, load_projects())
        _, cmd, prompt = build_command(p, a.task, a.mode, a.model)
        print(f"cwd: {p['path']}\n" + " ".join(cmd[:-1]) + "\n--- prompt ---\n" + prompt)
        return
    try:
        w = launch_worker(a.project, a.task, a.model, mode=a.mode)
    except (ValueError, RuntimeError, LookupError) as e:
        sys.exit(str(e))
    print(f"{w['name']} started · {w['id']} · view: claude attach {w['id']}")


SESSION_RE = re.compile(r"^[0-9a-f-]{8,40}$")


LINUX_TERMINALS = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"), ("xterm", "-e"))


def terminal_command(platform: str, cwd: str, session_id: str, which=shutil.which) -> tuple:
    """(command, needs a new console) that opens a terminal window resuming a session: Windows gives the process its own console,
    macOS asks Terminal through AppleScript, elsewhere the first terminal program found is used. (None, False) if there is none."""
    resume = ["claude", "--resume", session_id]
    if platform.startswith("win"):
        return resume, True
    if platform == "darwin":
        folder = cwd.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "Terminal" to do script "cd \\"{folder}\\" && claude --resume {session_id}"'
        return ["osascript", "-e", script], False
    for name, flag in LINUX_TERMINALS:
        if which(name):
            return [name, flag, *resume], False
    return None, False


def open_session(project, session_id):
    """Open a new terminal window resuming a Claude Code session in the project folder."""
    if not SESSION_RE.match(session_id or ""):
        raise ValueError("invalid session id")
    p = next((q for q in load_projects() if q["name"] == project), None)
    if p is None:
        raise ValueError("unknown project")
    cmd, new_console = terminal_command(sys.platform, p["path"], session_id)
    if cmd is None:
        raise RuntimeError(f"no terminal program found: run `claude --resume {session_id}` in {p['path']}")
    try:
        subprocess.Popen(cmd, cwd=p["path"], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if new_console else 0)
    except OSError as e:
        raise RuntimeError(f"could not open the terminal: {e}") from e


CURATION_PROJECT = "Vault curation"      # the "project" the curator's workers (and their cost) are filed under


# A background session in a git repository is made to work in a worktree before it may edit ("call EnterWorktree first"), which would leave the
# curator's edits in a copy the Chief never commits. The curator is the one worker that must edit the vault itself, so only it turns that off
# (for its own session, through --settings: nothing in the vault is changed).
BG_NO_ISOLATION = '{"worktree": {"bgIsolation": "none"}}'


def _vault_job_options(job: str) -> list:
    """`--model` and `--effort` of a job of the vault (`curation`, `sanitize`) from `phase_models` and `phase_efforts`."""
    model, effort = config_map("phase_models").get(job), config_map("phase_efforts").get(job)
    model = model if isinstance(model, str) and _MODEL_OK.match(model) else None
    _refuse_removed(model)
    return [*(("--model", model) if model else ()), *(("--effort", effort) if effort in EFFORTS else ())]


def curator_command(vault, prompt):
    """The curator's launch: (command, folder). It starts INSIDE the vault (which Claude Code must trust), so its edits are plain edits of
    its own working folder: started elsewhere with `--add-dir`, a session may refuse to write the vault and work in a copy instead."""
    return ["claude", *_vault_job_options("curation"), "--bg", "-n", "cos-curation", "--permission-mode", "auto", "--plugin-dir", str(workerask.plugin(STATE)), "--settings", BG_NO_ISOLATION,
            "--disallowedTools=" + ",".join(fixed_deny()), "--", prompt], str(vault)


def launch_curator(prompt):
    """Launch the vault curator: a `claude --bg` started in the vault. The prompt tells it to read the vault's CLAUDE.md first."""
    if not vault_enabled():
        raise RuntimeError("no vault configured")
    cmd, cwd = curator_command(VAULT, prompt)
    account = launch_account()
    _ready_account(cmd, cwd, account)
    with _LAUNCH_LOCK:
        r = _claude(cmd, account, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    m = re.search(r"backgrounded\s*·\s*([0-9a-f]{6,})", r.stdout + r.stderr)
    if not m:
        _refused(r.stdout + r.stderr, str(VAULT), "Vault", "vault")
        raise RuntimeError("claude --bg did not start: " + (r.stdout + r.stderr)[-400:])
    with _LAUNCH_LOCK:                                   # recorded so that its cost is counted too
        record_worker({"name": "cos-curation", "id": m[1], "project": CURATION_PROJECT, "cwd": str(VAULT), "task": "Vault curation",
                       "started": datetime.now().isoformat(timespec="seconds"), "model": "default", "phase": "curation",
                       "session": work_sessions().current_id(), **({"account": account["name"]} if account else {})})
    return {"id": m[1], "name": "cos-curation"}


def launch_sanitizer(prompt, stage):
    """Launch the vault audit: a read-only `claude --bg` started in the folder that holds the throw-away `stage` folders of copies (never
    the vault). The same folder every time, so Claude Code's trust has to be given once."""
    cmd = ["claude", "--bg", "-n", "cos-sanitize", "--permission-mode", "auto", "--plugin-dir", str(workerask.plugin(STATE)), "--settings", BG_NO_ISOLATION, "--disallowedTools=" + ",".join(fixed_deny()), "--", prompt]
    options = _vault_job_options("sanitize")
    model = options[1] if "--model" in options else None
    cmd[1:1] = options
    account, cwd = launch_account(), str(Path(stage).parent)
    _ready_account(cmd, cwd, account)
    with _LAUNCH_LOCK:
        r = _claude(cmd, account, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    m = re.search(r"backgrounded\s*·\s*([0-9a-f]{6,})", r.stdout + r.stderr)
    if not m:
        _refused(r.stdout + r.stderr, str(Path(stage).parent), "Vault audit", "sanitize")
        raise RuntimeError("claude --bg did not start: " + (r.stdout + r.stderr)[-400:])
    with _LAUNCH_LOCK:
        record_worker({"name": "cos-sanitize", "id": m[1], "project": CURATION_PROJECT, "cwd": str(Path(stage).parent), "task": "Vault audit",
                       "started": datetime.now().isoformat(timespec="seconds"), "model": model or "default", "phase": "sanitize",
                       "session": work_sessions().current_id(), **({"account": account["name"]} if account else {})})
    return {"id": m[1], "name": "cos-sanitize"}


ARCHIVE_DIRS = {"concept": "concepts", "spec": "specs", "plan": "plans", "analysis": "analyses"}   # docs/specs, docs/plans and docs/analyses in each project
ARCHIVE_LABELS = {"concept": ("Conceito aprovado", "Concept"), "spec": ("Spec aprovada", "Spec"), "plan": ("Plano aprovado", "Plan"),
                  "analysis": ("Análise aprovada", "Analysis")}   # (repo label in Portuguese, repo label in English)


def exclude_archive(root: Path) -> None:
    """Keep the archive folders out of the project's git, on this machine only: `.git/info/exclude` (never the project's own
    `.gitignore`, which is shared). Added once; a folder that is not a git repository, or any failure, changes nothing."""
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"], capture_output=True, text=True,
                           encoding="utf-8", timeout=15, creationflags=NO_WINDOW)
        if r.returncode != 0 or not r.stdout.strip():
            return
        target = Path(r.stdout.strip())
        target = target if target.is_absolute() else Path(root) / target
        have = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
        lines = [f"/docs/{d}/" for d in ARCHIVE_DIRS.values() if f"/docs/{d}/" not in have]
        if lines:
            target.parent.mkdir(parents=True, exist_ok=True)
            head = [] if "# Chief archive: local only, never committed" in have else ["# Chief archive: local only, never committed"]
            text = ("\n" if have and have[-1] else "") + "\n".join(head + lines) + "\n"
            with target.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
    except (OSError, subprocess.SubprocessError):
        pass


def archive_doc(kind, project, title, fid, created, text, lang="en"):
    """Archive an approved spec, plan or analysis: copy it to <project>/docs/{specs,plans,analyses}/ and leave a draft in the vault inbox.

    Never overwrites, commits or pushes, and keeps the folders out of git (`exclude_archive`). Returns a sentence describing what it did; raises ValueError if it cannot."""
    if kind not in ARCHIVE_DIRS or not (text or "").strip():
        raise ValueError("nothing to archive")
    p = next((x for x in load_projects() if x["name"] == project), None)
    if p is None:
        raise ValueError("unknown project")
    root = Path(p["path"])
    if not root.is_dir():
        raise ValueError("the project folder does not exist")
    day = (created or f"{datetime.now():%Y-%m-%d}")[:10]
    base = f"{day}-{slug(title)[:50].strip('-') or 'feature'}"
    pt_label, en_label = ARCHIVE_LABELS[kind]
    note = (f"> {en_label} approved in the Chief of Staff (request `{fid}`, project {p['name']}).\n\n" if lang == "en"
            else f"> {pt_label} no Chief of Staff (pedido `{fid}`, projeto {p['name']}).\n\n")
    exclude_archive(root)                    # local only: the archive never reaches the project's remote
    dest = root / "docs" / ARCHIVE_DIRS[kind] / f"{base}.md"
    where = f"docs/{ARCHIVE_DIRS[kind]}/{base}.md"
    if dest.exists():
        result = f"it already existed at {where}: not overwritten"
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(note + text.strip() + "\n", encoding="utf-8", newline="\n")
        result = f"copied to {where}"
    safe = re.sub(r'[<>:"/\\|?*]', "", p["name"]).strip() or DRAFT_TEXT["fallback"]
    draft = VAULT / "inbox" / f"{day} {safe} - {kind} {base[11:]}.md"
    if not vault_enabled():
        return result
    head = draft_header(safe, f"{datetime.now():%Y-%m-%d}") + DRAFT_TEXT["archived"].format(
        label=DRAFT_TEXT["labels"][kind], title=title, fid=fid, where=where)
    try:
        if not draft.exists():
            draft.write_text(head + text.strip() + "\n", encoding="utf-8", newline="\n")
            result += " and a draft in the vault"
    except OSError:
        result += " (no draft in the vault)"
    return result


# Files that are never committed by the pipeline, whatever the project's .gitignore says (names, not contents).
SECRET_FILES = re.compile(r"^(?:\.env(?:\..+)?|.*\.(?:pem|key|pfx|p12|keystore)|id_(?:rsa|dsa|ecdsa|ed25519)|credentials\.json|"
                          r"\.npmrc|\.pypirc|\.netrc|(?:secrets?|segredos?)(?:\.(?:json|ya?ml|toml|txt|ini|env|md))?)$", re.I)
SECRET_FILES_OK = re.compile(r"\.(?:example|sample|template|dist)$", re.I)


def secret_paths(paths) -> list:
    """The paths whose file name looks like a secret (`.env`, a private key, a credentials file); examples and templates pass."""
    return [x for x in paths if SECRET_FILES.match(x.rsplit("/", 1)[-1]) and not SECRET_FILES_OK.search(x)]


FALLBACK_IDENTITY = ("Chief", "chief@localhost")


def _identity_args(run) -> list:
    """`-c` options giving git a committer when it cannot work one out (a fresh server account has no name or e-mail, and the
    commit would fail and leave the request without an «Integrate»). Nothing is written to any config; an identity git
    already has is never replaced."""
    if run("var", "GIT_COMMITTER_IDENT").returncode == 0 and run("var", "GIT_AUTHOR_IDENT").returncode == 0:
        return []
    name, email = FALLBACK_IDENTITY
    return ["-c", f"user.name={name}", "-c", f"user.email={email}"]


def commit_worktree(path, message):
    """Commit everything in a feature's worktree (only after the review passes). Return (ok, sha or reason).

    Refuses folders without their own `.git`, so it never commits into a parent repository by mistake. Never pushes."""
    p = Path(path)
    if not p.is_dir() or not (p / ".git").exists():
        return False, "not a git repository (no .git of its own)"

    def run(*args):
        return subprocess.run(["git", "-C", str(p), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120, creationflags=NO_WINDOW)

    try:
        if run("add", "-A").returncode != 0:
            return False, "git add failed"
        if not run("status", "--porcelain").stdout.strip():
            return True, "no changes to commit"
        bad = secret_paths(run("diff", "--cached", "--name-only", "-z").stdout.split("\0"))   # -z: git quotes non-ASCII paths otherwise
        if bad:                                   # nothing is committed: the user looks at the worktree and decides
            run("reset", "-q")
            return False, "not committed: these look like secrets: " + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else "")
        r = run(*_identity_args(run), "commit", "-m", message)
        if r.returncode != 0:
            return False, ((r.stderr or r.stdout).strip() or "git commit failed")[-300:]
        return True, run("rev-parse", "--short", "HEAD").stdout.strip() or "ok"
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)


def stop_problem(worker_id, service: bool = True) -> "str | None":
    """Stop a worker session (`claude stop`; the conversation is kept). None when it worked, else the reason; never raises.

    A session still listed as open whose process already ended can only be stopped with Claude Code's service up (`bgservice`),
    which takes some seconds; `service=False` does not try that."""
    if not SESSION_RE.match(worker_id or ""):
        return "invalid id"
    account = account_of(worker_id)

    def run(cmd):
        return _claude(cmd, account, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")

    def stop() -> "str | None":
        r = run(["claude", "stop", worker_id])
        if getattr(r, "returncode", 0) == 0:
            return None
        return masking.mask((r.stderr or r.stdout or "").strip())[0][-300:] or "claude stop failed"

    try:
        problem = stop()
        if problem is None or not service or not any(s.get("id") == worker_id and session_state(s) in ACTIVE for s in _agents_of(account) or []):
            return problem
        with _LAUNCH_LOCK:                                   # no worker of the Chief starts in a service about to be closed
            return bgservice.stop_with_service(stop, run, accounts.env(account, os.environ), NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e) or type(e).__name__


def stop_worker(worker_id) -> bool:
    """`stop_problem` as a yes or no: whether the worker was stopped. The reason goes to the server's log."""
    problem = stop_problem(worker_id)
    if problem:
        print(f"[workers] {worker_id} was not stopped: {problem}", file=sys.stderr)
    return problem is None


def release_worker(worker_id) -> None:
    """Stop a worker a request no longer needs. Called with the requests locked, so what takes long goes on in the background."""
    if stop_problem(worker_id, service=False) is not None:
        threading.Thread(target=stop_worker, args=(worker_id,), daemon=True).start()


END_CHECKS, END_WAIT_S = 4, 0.5


def end_worker(worker_id: str) -> bool:
    """Stop a worker and make sure its session has ended (False when that cannot be confirmed): before its phase starts again on another
    account, so that the old one cannot wake up when its limit resets and write to the same files."""
    recorded = next((w.get("account") for w in load_workers() if w.get("id") == worker_id), None)
    if recorded and recorded not in {a["name"] for a in _accounts()}:         # renamed or removed: its session cannot be looked at
        return False
    stopped, account = stop_worker(worker_id), account_of(worker_id)
    for _ in range(END_CHECKS):
        listed = _agents_of(account)
        mine = [s for s in listed or [] if s.get("id") == worker_id]
        if listed is not None and (all(session_state(s) not in ACTIVE for s in mine) if mine else stopped):
            return True
        time.sleep(END_WAIT_S)
    return False


_CURSOR_RIGHT, _CURSOR_MOVE = re.compile(r"\x1b\[\d*C"), re.compile(r"\x1b\[\d*(?:;\d*)?[HfBE]")
_ESCAPE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b.|[\x00-\x08\x0b-\x1f]")
TERMINAL_LINES = 40


def worker_terminal(worker_id) -> "str | None":
    """The end of what a worker's terminal shows, as plain text without credentials. None: not one of this Chief's workers, or it could not
    be read. It is a picture of a screen, so spaces and repeated lines may be off: good enough to see what it is waiting for."""
    if not any(w.get("id") == worker_id for w in load_workers()):
        return None
    try:
        r = _claude(["claude", "logs", worker_id], account_of(worker_id), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    text = _ESCAPE.sub("", _CURSOR_MOVE.sub("\n", _CURSOR_RIGHT.sub(" ", (r.stdout or "").replace("\r", "\n"))))
    lines = [ln.rstrip() for ln in re.sub(r"(\[removed\]\n\s*)\S+", r"\1[removed]", masking.mask(text)[0]).splitlines()]   # a long value goes on in the next line
    return "\n".join([ln for ln in lines if len(ln.strip()) > 3][-TERMINAL_LINES:])


def cmd_workers(_):
    live = {s["id"]: s for s in sessions()}
    for w in load_workers():
        state = session_state(live[w["id"]]) if w["id"] in live else "finished"
        print(f"{w['name']:34} {w['id']} {state:10} {w['task'][:60]!r}")


REQUEST_STATUS = {"working": "working", "awaiting": "TO DECIDE", "failed": "FAILED", "done": "done", "cancelled": "cancelled"}


def _requests(include_closed: bool = False) -> list:
    """The requests as the running server shows them; without a server, what the state file says (read-only, possibly stale)."""
    try:
        feats = control.call(STATE, "GET", "/api/state")["features"]
    except control.ControlError:
        feats = _read_features()[::-1]
    return [f for f in feats if include_closed or f.get("status") not in ("done", "cancelled")]


def cmd_requests(a):
    rows = _requests(a.all)
    if not control.read(STATE):
        print("(the dashboard server is not running: this is the last saved state)")
    for f in rows:
        cost = f.get("cost") or {}
        money = f"  ~{report.money(cost['cost_usd'])}" if cost.get("cost_usd") else ""
        print(f"{f['id']:52} {f.get('kind', 'feature'):11} {f['stage']:6} {REQUEST_STATUS.get(f['status'], f['status']):10} {f['project']}{money}")
        print(f"    {f['title']}")
    if not rows:
        print("no open requests" if not a.all else "no requests")


def _act(a, action: str, body: dict | None = None) -> dict:
    try:
        f = control.find_request(_requests(include_closed=action == "ask"), a.request)
        return control.call(STATE, "POST", f"/api/features/{f['id']}/{action}", body)
    except control.ControlError as e:
        sys.exit(str(e))


def cmd_approve(a):
    f = _act(a, "approve")
    print(f"approved: {f['id']} is now {f['status']} on {f['stage']}")


def cmd_revise(a):
    f = _act(a, "revise", {"comment": a.comment})
    print(f"changes sent: {f['id']} is {f['status']} on {f['stage']}")


def cmd_ask(a):
    e = _act(a, "ask", {"question": a.question})
    print(f"question {e['n']} sent to {e.get('worker_name') or e['worker_id']}: the answer appears on the card and in `chief.py requests`")


def cmd_cancel(a):
    f = _act(a, "cancel")
    print(f"cancelled: {f['id']}")


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("home", help="where the application and the user's data live").set_defaults(f=cmd_home)
    sp.add_parser("doctor", help="check the dependencies and the configuration").set_defaults(f=cmd_doctor)
    ar = sp.add_parser("archify", help="install the audited copy of Archify (the code analysis on a project's page)")
    ar.add_argument("action", choices=("install",))
    ar.add_argument("folder", help="the folder with SKILL.md and bin/")
    ar.set_defaults(f=cmd_archify)
    c = sp.add_parser("costs", help="estimated AI cost per work session, project and model")
    c.add_argument("--project")
    c.add_argument("--json", action="store_true")
    c.set_defaults(f=cmd_costs)
    st = sp.add_parser("statusline", help="the Claude Code status line command that feeds the plan percentages to the Chief")
    st.add_argument("--then", help="another status line command to run first (its output is shown before ours)")
    st.add_argument("--account", help="whose numbers these are (a name in `accounts`), when they come from another machine; by default the account in use")
    st.set_defaults(f=cmd_statusline)
    ac = sp.add_parser("accounts", help="the Claude accounts and their state; `link <name>` shares the first one's configuration with another")
    ac.add_argument("action", nargs="?", choices=("show", "link"), default="show")
    ac.add_argument("name", nargs="?")
    ac.set_defaults(f=cmd_accounts)
    sp.add_parser("plan", help="plan usage (5-hour and 7-day) and how to connect it").set_defaults(f=cmd_plan)
    se = sp.add_parser("session", help="show the open work session, or end it")
    se.add_argument("action", nargs="?", choices=("show", "end"), default="show")
    se.set_defaults(f=cmd_session)
    sp.add_parser("projects").set_defaults(f=cmd_projects)
    s = sp.add_parser("status")
    s.add_argument("project", nargs="?")
    s.set_defaults(f=cmd_status)
    d = sp.add_parser("dispatch")
    d.add_argument("project")
    d.add_argument("--task", required=True)
    d.add_argument("--model")
    d.add_argument("--mode", help="permission mode of Claude Code (default: auto, or acceptEdits on a model profile)")
    d.add_argument("--dry-run", action="store_true")
    d.set_defaults(f=cmd_dispatch)
    sp.add_parser("workers").set_defaults(f=cmd_workers)
    r = sp.add_parser("requests", help="the pipeline's requests and what each is waiting for")
    r.add_argument("--all", action="store_true", help="include finished and cancelled requests")
    r.set_defaults(f=cmd_requests)
    for name, fn, text in (("approve", cmd_approve, "approve the phase a request is waiting on (the same gates as the dashboard)"),
                           ("cancel", cmd_cancel, "cancel a request")):
        c = sp.add_parser(name, help=text)
        c.add_argument("request", help="the request's id, the start of it, or part of its title")
        c.set_defaults(f=fn)
    rv = sp.add_parser("revise", help="ask for changes to the phase a request is waiting on")
    rv.add_argument("request")
    rv.add_argument("--comment", required=True)
    rv.set_defaults(f=cmd_revise)
    q = sp.add_parser("ask", help="ask a read-only worker a question about a request")
    q.add_argument("request")
    q.add_argument("question")
    q.set_defaults(f=cmd_ask)
    a = ap.parse_args()
    if a.cmd == "statusline":            # runs on every status line refresh: no start-up work, and it must never fail
        return cmd_statusline(a)
    try:
        home.ensure(HOME)
    except home.HomeError as e:
        sys.exit(str(e))
    a.f(a)


if __name__ == "__main__":
    main()
