#!/usr/bin/env python3
"""Chief of Staff dashboard: the state of every project and the feature pipeline. 127.0.0.1 only.

Reading: GET /api/state. Writing (approvals, launching workers): POST /api/features[/<id>/<action>],
only with a per-start token (X-Token header), the dashboard's own Origin and a small JSON body.

Usage: python app/server.py [--port 8780] [--home <data folder>] [--demo]

--demo starts on sample data in a throw-away folder with a simulated Claude Code: nothing real is read or launched.
"""
import argparse
import atexit
import hashlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP.parent / "scripts"))
sys.path.insert(0, str(APP))
if os.environ.get("CHIEF_WAIT_PID", "").isdigit():       # a restart: the server being replaced must be gone before this one touches anything
    import waitpid
    waitpid.wait_for_exit(int(os.environ.pop("CHIEF_WAIT_PID")))
import nowindow  # noqa: E402
nowindow.install()          # the server's own git / claude commands never open a console window
import launchargs  # noqa: E402
if launchargs.home_arg(sys.argv):    # must be known before `chief` reads the configuration (`--home X` and `--home=X`)
    os.environ["CHIEF_HOME"] = launchargs.home_arg(sys.argv)
DEMO = "--demo" in sys.argv
if DEMO:                              # the data folder must exist before `chief` reads its configuration
    import demo  # noqa: E402
    _DEMO_DIR = demo.prepare_dir(os.environ.get("CHIEF_DEMO_DIR") or tempfile.mkdtemp(prefix="chief-demo-"))
    atexit.register(shutil.rmtree, _DEMO_DIR, True)
    os.environ["CHIEF_HOME"] = str(demo.seed(_DEMO_DIR))
import chief  # noqa: E402
import control  # noqa: E402
import features  # noqa: E402
import home  # noqa: E402
import sessions  # noqa: E402
import modelsettings  # noqa: E402
import settings  # noqa: E402
import fanout  # noqa: E402
import scope  # noqa: E402
import gates  # noqa: E402
import pipelines  # noqa: E402
import pipelines_store  # noqa: E402
import prompts_kinds  # noqa: E402
import prompt_refs  # noqa: E402
import prompts_integration  # noqa: E402
import splitplan  # noqa: E402
from alerts import Alerts  # noqa: E402
import trust  # noqa: E402
from curation import CurationError, Curator  # noqa: E402
from sanitize import SanitizeError, Sanitizer  # noqa: E402
from mapsync import MapError, Mapper  # noqa: E402
from features import FeatureError, Features, open_requests, request_from_todo  # noqa: E402
from i18n import request_lang, translate  # noqa: E402
from onboarding import Onboarding  # noqa: E402
from pending import Pending, PendingError  # noqa: E402
from proposals import ProposalError, Proposals  # noqa: E402
import analysisrun  # noqa: E402
import archify  # noqa: E402
import codelangs  # noqa: E402
import composecheck  # noqa: E402
import diagramcheck  # noqa: E402
import diagramrun  # noqa: E402
import dockerstack  # noqa: E402
import document_flow  # noqa: E402
import documents  # noqa: E402
import finish  # noqa: E402
import install  # noqa: E402
import installlog  # noqa: E402
import junction  # noqa: E402
import landing  # noqa: E402
import planusage  # noqa: E402
import profiles  # noqa: E402
import projectpage  # noqa: E402
import projectview  # noqa: E402
import report  # noqa: E402
import usage  # noqa: E402
import workerask  # noqa: E402

if DEMO:                              # swap `claude`, the GitHub CLI, terminals and cloning for harmless stand-ins
    demo_runtime = demo.install(chief, settings)

_NO_MATCH = object()          # what a group of routes returns for a path that is not its own
TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 16_384
GRACE_S = 15
PORT = chief.CFG.get("dashboard_port", 8780)

_live = {"map": None, "background": frozenset()}  # map: id -> state; None = claude could not be queried (assumed active)
_live_lock = threading.Lock()


def _is_active(worker_id: str) -> bool:
    m = _live["map"]
    return True if m is None else m.get(worker_id) in chief.ACTIVE


def _is_busy(worker_id: str) -> bool:
    """Working right now (not just a session left open waiting for input)."""
    m = _live["map"]
    return True if m is None else m.get(worker_id) in chief.BUSY


def _asking(worker_id: str) -> bool:
    """Does this worker wait for the user's answer or permission?"""
    return any(a["worker"] == worker_id for a in workerask.pending(chief.STATE / "asks", _live["map"]))


def _in_background(worker_id: str) -> bool:
    """Is it idle only because it waits for a background sub-agent of its own? Then it has not stopped."""
    return worker_id in _live.get("background", ())


def _look(sessions) -> None:
    """Remember what `claude agents` said (None: it could not be asked)."""
    _live.update(map=_states(sessions), background=frozenset(s["id"] for s in sessions or [] if chief.has_background_work(s)))


def _states(sessions) -> "dict | None":
    return None if sessions is None else {s["id"]: chief.session_state(s) for s in sessions}


SESSIONS = chief.work_sessions()                  # work sessions: what "Done" and the history are scoped to
LEDGER = usage.Ledger(chief.STATE / "usage.json")  # what each worker cost, measured from the Claude Code logs
_BRANCHES: dict = {}                              # project path -> (time, branches): only successful reads are kept
_BRANCHES_TTL_S = 30


def _repo_branches(path) -> "set | None":
    """The `feat/*` branches the repo has, or None when git cannot be read (missing folder, timeout, git error)."""
    key = str(path)
    hit = _BRANCHES.get(key)
    if hit and time.monotonic() - hit[0] < _BRANCHES_TTL_S:
        return hit[1]
    try:
        if not Path(path).is_dir():
            return None
        r = subprocess.run(["git", "-C", str(path), "for-each-ref", "--format=%(refname:short)", "refs/heads/feat/"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return None
        found = set(r.stdout.split())
    except (OSError, subprocess.SubprocessError):
        return None
    _BRANCHES[key] = (time.monotonic(), found)
    return found


def _landed(f: dict) -> bool:
    """Whether a request's work has reached the project (installed or closed, or its branch is merged or gone); any doubt means «no»."""
    try:
        if f.get("landing") in ("install", "closed"):
            return True
        if not f.get("path"):
            return False
        branches = _repo_branches(f["path"])
        if branches is None:
            return False
        if finish.branch_of(f["id"]) not in branches:
            return True
        # merged by hand, the branch still there; one nobody committed to is «merged» for git too, and that one has not landed
        return any(h["event"] == "committed" for h in f.get("history", [])) and bool(_finish_of(f).get("merged"))
    except Exception:
        return False


def _touched(f: dict) -> list:
    """The files a request touches or plans to touch; any failure means none."""
    try:
        return scope.touched_files(f, Path(f["path"]), chief.STATE / "features" / f["id"])
    except Exception:
        return []


def _junction_update(fid: str, run: str, patch: dict) -> bool:
    """A junction test says where it is or how it ended (called from its own thread)."""
    kept = FEATURES.junction_update(fid, run, patch)
    invalidate_cache()
    return kept


JUNCTIONS = None if DEMO else junction.Junctions(chief.HOME, on_update=_junction_update)   # tests the junction before «Integrate»; the demo runs nothing
DOCRUN = None if DEMO else diagramrun.Verifier(chief.HOME, lambda: FEATURES, chief.secret_paths)      # checks every diagram; the demo runs nothing


def _keep_diagram(f: dict, html, record: dict) -> None:
    """A diagram whose request closes becomes the project's, with what it cost so far (the ticker corrects it later)."""
    DOCS.save(f["path"], record, html)
    DOCS.note_costs({k: v for k, v in usage.request_costs(LEDGER.load()).items() if k == f["id"]})


FEATURES = Features(chief.STATE, chief.launch_worker, _is_active, grace_s=GRACE_S, is_busy=_is_busy,
                    on_release=chief.release_worker, auto_review=True, committer=chief.commit_worktree,
                    publisher=chief.archive_doc, note_lang=chief.SCHEMA["name"],
                    has_vault=chief.vault_enabled(), session=SESSIONS.current_id, on_launch=chief.tag_worker, limit=chief.worker_limit,
                    route=chief.route, tools=chief.tools_for, live_known=lambda: _live["map"] is not None,
                    route_step=chief.route_step, tools_for_step=chief.tools_for_step,
                    cleaner=lambda *a: chief.cleanup_request(*a), integrator=lambda *a: _integrate(*a), pipeline_home=lambda: chief.HOME,
                    slots=chief.profile_slots, is_profile=lambda m: m in chief.model_profiles(), polish=chief.review_polish, polish_checks=chief.validation_polish, resume=None if DEMO else chief.resume_worker, resolve=chief.resolve_profile,
                    installable=lambda path: _installable(path),
                    junctions=JUNCTIONS, tests_entry=lambda name: junction.read_entry(chief.HOME, name),
                    accounts=SimpleNamespace(other=chief.other_account, lost_login=chief.login_lost, end=chief.end_worker, leave=chief.leave_account, ready=chief.can_launch),
                    api_error=chief.worker_api_error, asking=_asking, background=_in_background,
                    document_command=lambda: chief.diagram_command(), keep_document=lambda *a: _keep_diagram(*a),
                    make_source=lambda path, commit, dest: documents.make_source(path, commit, dest, chief.secret_paths), verifier=DOCRUN,
                    scope_check=lambda project: not DEMO and chief.scope_check(project), landed=_landed, touched=_touched)
TICK_S = 10
PENDING = Pending(chief.STATE)
def _trust_target(path) -> str:
    """A request's folder is inside the Chief's state folder, which is outside the trusted application folder: ask for the whole
    state folder once, not for every new request."""
    inside = trust.norm(path).lower().startswith(trust.norm(chief.STATE).lower() + "/") and trust.repo_root(path) is None
    return str(chief.STATE) if inside else str(path)


TRUST = trust.TrustAlerts(chief.STATE / "trust.json",
                          lambda: [chief.VAULT if chief.vault_enabled() else "", chief.STATE, *(p["path"] for p in chief.load_projects() if p.get("path"))],
                          widen=_trust_target)


def _auto_trust_state() -> None:
    """The Chief's own state folder is trusted without a click unless the user turned that off; any other folder waits for the user."""
    if DEMO or not chief.CFG.get("auto_trust_state", True):
        return
    try:
        trust.auto_grant_state(chief.STATE)
    except trust.TrustError as e:
        print(f"[trust] could not trust the state folder: {e}", file=sys.stderr)


def _untrusted(path, name, kind, message) -> None:
    """A launch was refused: if it was for the state folder it is trusted now (the next try works); else an alert waits for the user."""
    if trust.norm(_trust_target(path)) == trust.norm(chief.STATE):
        _auto_trust_state()
    TRUST.add(path, name, kind, message)


chief.UNTRUSTED_HOOK = _untrusted   # a refused launch raises an alert
_auto_trust_state()
_last_alerts: list = []
ALERTS = Alerts()                           # a worker stuck on a prompt or a failed request, once it has lasted a few minutes
PROPOSALS = Proposals(chief.STATE)          # requests that workers suggested; only the user turns one into a request


def _curator_worker_state(worker_id: str):
    m = _live["map"]
    return None if m is None else m.get(worker_id, "finished")


CURATOR = Curator(chief.VAULT, chief.STATE / "curation.json", chief.launch_curator, _curator_worker_state,
                  chief.commit_worktree, chief.stop_worker, schema=chief.SCHEMA, limit=chief.worker_limit, free=chief.account_free)


def _inbox_backlog():
    ds = CURATOR.drafts()
    return len(ds), max((time.time() - p.stat().st_mtime for p in ds), default=0.0)


SANITIZER = Sanitizer(chief.VAULT, chief.STATE / "sanitize.json", chief.ROOT / ".sanitize" / "stage", chief.launch_sanitizer, _curator_worker_state,
                      chief.commit_worktree, chief.stop_worker, chief.SCHEMA, curator=lambda: CURATOR.status(),
                      config=lambda: chief.CFG.get("sanitizer"), limit=chief.worker_limit, drafts=_inbox_backlog,
                      note_lang=chief.SCHEMA["name"],
                      known_paths=lambda: {p["name"]: p["path"] for p in chief.load_projects() if p.get("path")},
                      free=chief.account_free)

def _vault_busy() -> str:
    cu = CURATOR.status()
    if cu.get("running"):
        return "the vault curation is running"
    if cu.get("blocked"):
        return "the vault curation is blocked"
    return "the vault sanitizer is running" if SANITIZER.status()["running"] else ""


MAPPER = Mapper(chief.VAULT, chief.STATE / "vaultmap.json", chief.ROOT / ".sanitize" / "mapstage", chief.launch_sanitizer, _curator_worker_state,
                chief.commit_worktree, chief.stop_worker, chief.SCHEMA["hub_dirs"], busy=_vault_busy, config=lambda: chief.CFG.get("vault_map"),
                limit=chief.worker_limit, note_lang=chief.SCHEMA["name"], free=chief.account_free)
_MAP_SEEN = {"curation": None}

ONBOARD = Onboarding(chief.STATE / "onboarding.json", chief.launch_worker, _is_active,
                     lambda: CURATOR.start(force=True), lambda: CURATOR.status()["running"], chief.stop_worker,
                     schema=chief.SCHEMA)


def _onboard(project: dict) -> str:
    """Launch the new project's extraction into the vault; if it fails the project stays registered anyway."""
    if not chief.vault_enabled():
        return "no vault configured: the project was added without a note"
    try:
        if ONBOARD.start(project, chief.VAULT).get("waiting"):
            return (f"to extract the information into the vault, open claude once in {project['path']} and accept the folder trust: "
                    "the extraction then starts by itself")
        return "extracting the project's information into the vault"
    except Exception as e:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        return f"could not launch the extraction into the vault ({str(e)[:120]})"


_cache = {"at": 0.0, "state": None}
CACHE_S = 4


def invalidate_cache() -> None:
    _cache["at"] = 0.0


def build_state() -> dict:
    """The dashboard's state, rebuilt at most every CACHE_S. Building it asks Claude Code for its sessions, which can take many
    seconds: a request that arrives meanwhile gets the previous state instead of waiting, unless an action has just changed
    something (the cache was invalidated), in which case it waits for the fresh one."""
    cached = _cache["state"]
    if cached is not None and time.monotonic() - _cache["at"] < CACHE_S:
        return cached
    stale_ok = cached is not None and _cache["at"] > 0
    if not _live_lock.acquire(blocking=not stale_ok):
        return cached
    try:
        if _cache["state"] is not None and time.monotonic() - _cache["at"] < CACHE_S:
            return _cache["state"]
        state = _build_state_uncached()
        _cache.update(at=time.monotonic(), state=state)
        return state
    finally:
        _live_lock.release()


def _limited_workers(sessions: list, requests: list) -> list:
    """The running workers a usage limit has stopped, each with how long until it resets (None if the notice gives no time)."""
    now = datetime.now()
    by_worker = {f.get("worker_id"): f for f in requests}
    out = []
    for s in sessions:
        if chief.session_state(s) not in chief.ACTIVE:
            continue
        n, f = chief.worker_limit(s["id"]), by_worker.get(s["id"])
        if n and not (f and FEATURES.never_repeated(f)):       # its card says what happened: no restart to announce
            out.append({"id": s["id"], "kind": n.get("kind", "session"), "auto": bool(n.get("auto")),
                        "resumes_in_s": planusage.resumes_in(n, now)})
    return out


def pipeline_catalog() -> dict:
    """What the pipeline editor may offer: the closed sets the validator accepts (so the form can never invent a value)."""
    return {"modes": list(pipelines.MODES), "risky_modes": list(pipelines.RISKY_MODES), "types": ["worker", "check", "approval"],
            "gates": sorted(gates.GATES), "prompt_refs": list(prompt_refs.REFS), "verdicts": list(pipelines.VERDICTS),
            "input_names": list(pipelines.INPUT_NAMES), "end": pipelines.END, "max_steps": pipelines.MAX_STEPS,
            "max_rounds": pipelines.MAX_ROUNDS, "id_pattern": pipelines.PIPELINE_ID.pattern, "step_pattern": pipelines.STEP_ID.pattern}


def _in_scope(f: dict, session_id: str, every=()) -> bool:
    """Open requests always belong on the dashboard; finished or cancelled ones only in the session that closed them. A closed
    request that was split stays while any of its parts, or its integration request, is still open (it leads to them)."""
    if report.in_scope(f, session_id):
        return True
    split = f.get("split") or {}
    ids = {t.get("part_id") for t in split.get("tasks") or []} | {split.get("integration")}
    return any(x["id"] in ids and x["status"] not in ("done", "cancelled") for x in every)


def _session_summary(session_id: str, in_scope: list) -> dict:
    """The small block the header shows: how long, how much (estimated), how many requests closed."""
    cur = SESSIONS.current() or {}
    t = usage.aggregate(LEDGER.load(), session=session_id)
    return {"id": session_id, "started": cur.get("started", ""), "active_s": SESSIONS.active_seconds(cur) if cur else 0,
            "cost_usd": t["cost_usd"], "unpriced": bool(t["unpriced_models"]), "workers": t["workers"],
            "closed": sum(1 for f in in_scope if f.get("status") in ("done", "cancelled"))}


def _measure_costs() -> None:
    """Read the Claude Code logs of the workers and update the ledger (the demo has nothing real to read)."""
    if not DEMO:
        LEDGER.refresh(chief.load_workers(), chief.CFG.get("prices"), chief.model_profiles())
        DOCS.note_costs(usage.request_costs(LEDGER.load()))


def _plan_block(ledger: dict) -> dict:
    return report.plan_summary(ledger, chief.plan_view())


def _costs_report() -> dict:
    ledger = LEDGER.load()
    return {**report.build(SESSIONS, ledger, FEATURES.list(), chief.load_workers(), chief.CFG.get("prices"), {**_plan_block(ledger), "setup": chief.plan_setup()})}


GIT_CACHE = projectpage.GitCache()   # git is never run per row per refresh: 60 s per project
STACKS = dockerstack.Stacks()        # «Docker services»: compose state (10 s cache) and Start/Stop, run by the server
INSTALL_LOG = installlog.InstallLog(chief.STATE / "installs.json")      # the last install and the commits that worked, per folder
INSTALLS = install.Installer(other_busy=STACKS.busy, on_done=lambda path: _install_done(path), log=INSTALL_LOG,      # «Install on this server»
                             on_phase=lambda path: invalidate_cache())
STACKS.blocked = INSTALLS.busy       # Start/Stop wait while the project is being installed
DOCS = documents.Store(chief.STATE)      # «Diagrams and analysis»: the last version of each document, outside the repo
RUNS = None if DEMO else analysisrun.Runs(chief.HOME, DOCS, chief.secret_paths)      # one code analysis at a time; the demo runs nothing
TICKETS = documents.Tickets()            # what opens a document: never the token
DOC_FACTS = projectpage.TtlCache(ttl_s=60)
DOC_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
           "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'")      # it holds the repo's text: no token, no API, no requests.
# Two exceptions no CSP stops in Chrome: WebRTC (`webrtc 'block'` was tried) sends packets out, `<link rel="preconnect">` opens a connection
NO_GIT = "This project does not use git"
NO_COMMITS = "This project has no commits yet"
NO_LANGUAGE = "No language that can be analysed here (Python, TypeScript/JavaScript, Java, Kotlin)"
DEMO_ANALYSIS = "the code analysis is disabled in the demo"
NO_ORIGIN = "This project has no origin address that Archify accepts (https or ssh)"
NO_CHROME = "Chrome was not found: a diagram is checked in it"
LONG_PATH = "The folders of the Chief have names too long, or with characters that a permission rule cannot have"
IN_USE = "this document is being made: wait for it or cancel it first"
DIAGRAM_MESSAGES = (NO_GIT, NO_COMMITS, NO_LANGUAGE, DEMO_ANALYSIS, NO_ORIGIN, NO_CHROME, LONG_PATH, IN_USE)


def _integrate(path, work, branch, expect=None) -> dict:
    """The integrator of `Features`. The first merge in a project the Chief never installed keeps the commit before it (also when
    the push is refused): if the first install then fails its verification, that is what there is to go back to."""
    res = chief.integrate_request(path, work, branch, expect)
    if expect is not None and res.get("merged"):
        INSTALL_LOG.note_before(path, expect.get("head", ""))        # the demo's merge has none
    return res


def _install_entry(p: dict) -> tuple[dict, str]:
    """The project's install entry, read from projects.json on every use (a hand edit applies without a restart), with the
    verification it gets (`install.effective`)."""
    cfg, err = install.read_config(chief.HOME)
    entry, why = install.config_for(cfg, p["name"])
    err = err or why
    return install.effective(p["path"], entry, err), err


def _translated_lines(text: str, lang: str) -> str:
    return "\n".join(translate(line, lang) for line in text.split("\n"))


def _result_text(last: dict, lang: str) -> str:
    """The output of a result in `lang`. The default verification says one fixed line per service; anything else is one message,
    and the output of a command of the project's is never taken apart."""
    text = last.get("output", "")
    lined = last.get("default") and last.get("state") == "verify-failed"
    return (_translated_lines if lined else translate)(text, lang)


def _shown_result(last: dict, lang: str) -> dict:
    """The last result for the page. The cards are built in English and cached for every language, so the Portuguese text of
    the output goes along (`output_pt`) and the page picks."""
    out = {**last, "output": _result_text(last, lang), "services": _translated_lines(last.get("services", ""), lang),
           "steps": [translate(s, lang) for s in last.get("steps") or []]}
    pt = _result_text(last, "pt")
    if pt != last.get("output", ""):
        out["output_pt"] = pt
    return out


def install_block(p: dict, lang: str) -> dict | None:
    """«Install on this server» for the project page: how it installs and the last result. Cheap: no git, no docker."""
    if DEMO or not p.get("path") or not Path(p["path"]).is_dir() or not (Path(p["path"]) / ".git").exists():
        return None
    entry, err = _install_entry(p)
    st = INSTALLS.status(p["path"])
    last = st["last"] and _shown_result(st["last"], lang)
    method, verify, kind = install.method_of(p["path"], entry), entry.get("verify") or {}, entry["verification"]
    return {"method": method, "command": shlex.join(entry.get("command") or []), "verification": kind,
            "verify": shlex.join(verify.get("command") or []) if method and not verify.get("default") else "",
            "verify_timeout": verify.get("timeout"), "verify_example": install.VERIFY_EXAMPLE if kind == "none" else "",
            "can_verify": install.can_verify(st["last"], verify, method),
            "history": INSTALL_LOG.problem(), "error": translate(err, lang), "busy": st["busy"], "phase": st["phase"], "last": last}


def _install_done(path: str) -> None:
    """An install ended: the Docker state is read again and, when it worked, the requests it contains are over."""
    STACKS.invalidate(path)
    last = INSTALLS.status(path)["last"] or {}
    if landing.closes(last):
        if last.get("default"):
            FEATURES.installed(path, last["started"], verified="default", services=composecheck.names(last.get("services", "")))
        else:
            FEATURES.installed(path, last["started"], verified=last["state"] == "verified" if "state" in last else None)
    invalidate_cache()


def _project_at(path) -> dict | None:
    return next((p for p in chief.load_projects() if p.get("path") and Path(p["path"]) == Path(path)), None)


def _installable(path) -> bool:
    """Can the project in this folder be installed on this machine? Never in the demo, nor without a compose file or a command. An
    invalid install entry counts: the card shows what is wrong with it instead of ending the request."""
    p = _project_at(path)
    block = (install_block(p, "en") if p else None) or {}
    return bool(block.get("method") or block.get("error"))


def install_plan(p: dict, lang: str) -> dict:
    entry, err = _install_entry(p)
    pl = install.plan(p["path"], entry, config_error=err, conflicts=dockerstack.foreign_containers)
    return _translated_plan(pl, lang)


def _translated_plan(pl: dict, lang: str) -> dict:
    """A plan of «Integrate» or «Install» with its problems and notes in the page's language."""
    return {**pl, **{k: [translate(x, lang) for x in pl[k]] for k in ("problems", "notes") if k in pl}}


def verify_plan(p: dict, lang: str) -> dict:
    """«Verify again»: only the verification command, on the commit of the last install."""
    entry, err = _install_entry(p)
    pl = install.verify_plan(p["path"], entry, err, INSTALLS.status(p["path"])["last"])
    return {**pl, "problems": [translate(x, lang) for x in pl["problems"]]}


def docker_block(p: dict, lang: str) -> dict | None:
    """The project's compose stack for its page, or None (no compose file, no folder, or the demo, which never touches Docker)."""
    if DEMO or not p.get("path") or not Path(p["path"]).is_dir():
        return None
    st = STACKS.status(p["path"])
    if st and st.get("error"):
        st = {**st, "error": translate(st["error"], lang)}
    if st and st.get("last"):
        st = {**st, "last": {**st["last"], "output": translate(st["last"].get("output", ""), lang)}}
    return st


def _code_of(path: str) -> dict:
    """What the last commit holds to analyse: {why, proposals}."""
    if chief.git(path, "rev-parse", "--verify", "--quiet", "HEAD") is None:
        return {"why": NO_COMMITS, "proposals": []}
    files, _ = codelangs.tree(path)
    return {"why": "" if codelangs.supported(files) else NO_LANGUAGE, "proposals": codelangs.propose(files)}


def _document_row(path: str, r: dict, lang: str) -> dict:
    """A document for the page: without its list of files nor anything about processes, and saying whether it still holds."""
    out = {k: v for k, v in r.items() if k not in (*analysisrun.PRIVATE, "files", "html", "run")}
    if r.get("commit"):          # the commit and the time are in the key: a new version never gets the state of the one before
        out.update(files_n=len(r["files"]), fresh=DOC_FACTS.get(("fresh", r["id"], r["commit"], r.get("at")), lambda: documents.freshness(path, r)))
    if r.get("run"):
        run = {k: v for k, v in r["run"].items() if k in ("state", "reason", "at")}
        out["run"] = {**run, "reason": translate(run.get("reason", ""), lang)}
    return out


def diagrams_block(p: dict, lang: str) -> dict | None:
    """«Diagrams and analysis» for the project page: the documents, what can be asked for, and why nothing can: `reason` for the
    analysis and `diagram_reason` for the diagrams, each with its own (a project with no language to analyse can still be drawn)."""
    if DEMO:
        return None
    path = p["path"]
    git = (Path(path) / ".git").exists()
    code = DOC_FACTS.get(("langs", path), lambda: _code_of(path)) if git else {"why": NO_GIT, "proposals": []}
    tool = DOC_FACTS.get(("archify",), lambda: archify.problem(chief.HOME))
    base = NO_GIT if not git else NO_COMMITS if code["why"] == NO_COMMITS else ""
    rows = [_document_row(path, r, lang) for r in DOCS.list(path)]
    have = {(r["lang"], r["folder"]) for r in rows if r["kind"] == "analysis"}
    return {"reason": translate((NO_GIT if not git else "") or tool or code["why"], lang), "diagram_reason": translate(base or _diagram_reason(path, tool), lang),
            "branch": GIT_CACHE.get(path, chief.git_info).get("branch", ""), "commit": (chief.git(path, "rev-parse", "HEAD") or "") if git and not base else "",
            "langs": list(codelangs.LANGS), "proposals": [x for x in code["proposals"] if (x["lang"], x["folder"]) not in have], "rows": rows,
            "diagrams": [_open_diagram(f) for f in map(_with_landing, FEATURES.list()) if f.get("document") and f["status"] not in CLOSED and _same_folder(f.get("path"), path)]}


def _diagram_reason(path: str, tool: str) -> str:
    """Why a project with commits cannot be drawn, or "". The address of its `origin` is never shown: it may hold a password."""
    if not diagramcheck.origin_ok(chief.git(path, "remote", "get-url", "origin") or ""):
        return NO_ORIGIN
    return tool or ("" if archify.chrome() else NO_CHROME) or ("" if chief.diagram_rules_ok() else LONG_PATH)


def _open_diagram(f: dict) -> dict:
    return {"request": f["id"], "kind": f["document"]["kind"], "subject": f["document"]["subject"], "status": f["status"], "verifying": f.get("verifying", False)}


def _same_folder(a, b) -> bool:
    return documents.folder_key(a or "") == documents.folder_key(b or "")


class NotFound(FeatureError):
    """Answered with 404."""


def document_action(p: dict, body: dict, lang: str) -> dict:
    """Generate, ask for, cancel, open or remove a document of this project. The page only names a type and a subject, or a language and a
    folder: they are checked here. The folder and the commit are never the page's to say."""
    path, action, id = p["path"], body.get("action"), body.get("id")
    if action == "generate":
        why = diagrams_block(p, "en")["reason"] or codelangs.check(body.get("lang"), body.get("folder", ""), codelangs.tree(path)[1])
        if why:
            raise FeatureError(why)
        try:
            RUNS.start(path, body["lang"], body.get("folder", ""))
        except ValueError as e:
            raise FeatureError(str(e)) from e
    elif action == "cancel":
        if not RUNS.cancel(path, id):
            raise NotFound("document not found")
    elif action == "open":
        if DOCS.html(path, id) is None:
            raise NotFound("document not found")
        return {"ok": True, "url": f"/document/{id}/{TICKETS.issue(path, id)}"}
    elif action == "request":
        f = _request_diagram(p, body, lang)
        return {"ok": True, "request": f["id"], "diagrams": diagrams_block(p, lang)}
    elif action == "open_new":
        return {"ok": True, "url": _open_new(path, body.get("request"))}
    elif action == "remove":
        _remove_document(path, id)
    else:
        raise FeatureError("unknown action")
    return {"ok": True, "diagrams": diagrams_block(p, lang)}


def _request_diagram(p: dict, body: dict, lang: str) -> dict:
    """A diagram of the last commit, drawn by a worker: a request like the others, from here on."""
    path, chosen, kind, subject = p["path"], body.get("phase_models"), body.get("type"), body.get("subject", "")
    if not isinstance(kind, str) or not isinstance(subject, str):
        raise FeatureError(document_flow.UNKNOWN_KIND)
    _check_menu_models(chosen)
    why = diagrams_block(p, "en")["diagram_reason"]
    if why:
        raise FeatureError(why)
    try:
        return FEATURES.create_document(p["name"], path, kind, subject, lang, chief.git(path, "rev-parse", "HEAD"), chief.git_info(path).get("branch", ""), chosen)
    finally:
        invalidate_cache()


def _open_new(path: str, fid) -> str:
    """The address of a diagram that waits for the user: only the page that was checked, and only while it waits."""
    f = next((x for x in FEATURES.list() if x["id"] == fid and _same_folder(x.get("path"), path)), None)
    page = FEATURES.new_page(fid) if f else None
    if page is None:
        raise NotFound("document not found")
    return f"/document/{fid}/{TICKETS.issue(path, fid, page)}"


def _remove_document(path: str, id) -> None:
    rec = DOCS.get(path, id)
    if not rec:
        raise NotFound("document not found")
    if (rec.get("run") or {}).get("state") in analysisrun.LIVE or (rec["kind"] in document_flow.KINDS and FEATURES.open_document(path, rec["kind"], rec["subject"])):
        raise FeatureError(IN_USE)
    if not DOCS.remove(path, id):
        raise NotFound("document not found")


_WORKER_KEYS = ("id", "name", "state", "model", "started", "phase", "request")


def find_project(name: str) -> dict | None:
    """The visible project with exactly this name whose folder exists (hidden domains are never served)."""
    if not name:
        return None
    same = [x for x in chief.load_projects() if x["name"] == name]
    p = same[0] if len(same) == 1 else None      # two projects with one name cannot be told apart: served by neither
    return p if p and p.get("path") and Path(p["path"]).is_dir() else None


def _feats_with_cost(ledger: dict) -> list:
    costs = usage.request_costs(ledger)
    return [{**_with_landing(f), "cost": costs.get(f["id"])} for f in FEATURES.list()]


def project_rows() -> list:
    ledger, pending = LEDGER.load(), PENDING.list()
    feats = _feats_with_cost(ledger)
    rows, projects = [], chief.load_projects()
    dup = projectpage.duplicate_names(projects)
    with_folder = [p for p in projects if p.get("path") and Path(p["path"]).is_dir()]
    gits = projectpage.git_for_paths(GIT_CACHE, [p["path"] for p in with_folder], chief.git_info)
    for p in projects:
        git = gits.get(p["path"], {"git": False}) if p in with_folder else {"git": False}
        fixes = projectview.fixes(p["name"], feats, FEATURES.artifacts, pending)
        cost = usage.aggregate(ledger, project=p["name"])["cost_usd"]
        rows.append(projectpage.project_row(p, git, feats, len(fixes), cost, p["name"] in dup))
    return sorted(rows, key=lambda r: (r["attention"], r["name"].lower()))


def project_page(p: dict) -> dict:
    ledger = LEDGER.load()
    note = Path(p["hub"]) if chief.vault_enabled() and p.get("hub") else None
    workers = [{k: w.get(k) for k in _WORKER_KEYS} for w in build_state()["workers"] if w.get("project") == p["name"]]
    todos = [{"id": t.get("id"), "title": projectview.redact(str(t.get("title", ""))), "status": t.get("status"),
              "summary": projectview.redact(str(t.get("summary", "")))}
             for t in PENDING.list() if t.get("project") == p["name"]]
    for w in workers:
        w["project"] = p["name"]
    page = projectpage.project_detail(p, GIT_CACHE.get(p["path"], chief.git_info), note, _feats_with_cost(ledger),
                                      FEATURES.artifacts, [{**t, "project": p["name"]} for t in todos], workers,
                                      usage.request_costs(ledger), usage.aggregate(ledger, project=p["name"]))
    page["workers"] = [{k: w[k] for k in _WORKER_KEYS} for w in page["workers"]]
    page["todos"] = [{k: t[k] for k in ("id", "title", "status", "summary")} for t in page["todos"]]
    return page


CARD_FACTS = projectpage.TtlCache(ttl_s=30)      # git facts of a card (what it left behind, the size of its change): 30 s is fresh enough
CLOSED = ("done", "cancelled")


def _finish_of(f: dict) -> dict:
    """What a closed request left in its project's repo (git is asked at most once every 30 s per request)."""
    work = chief.STATE / "features" / f["id"] / "work"
    return CARD_FACTS.get(("finish", f["id"]), lambda: chief.request_finish(f["path"], work, f["id"]))


def _landing_of(f: dict) -> str:
    """The step a finished request still misses: "integrate", "install" or "". One git call per project says which branches
    still exist; only those are looked at closer. A problem with one request is said and never hides the others."""
    if not landing.candidate(f):
        return ""
    try:
        if f.get("landing") == landing.INSTALL:
            return landing.step(f, None, CARD_FACTS.get(("installable", f["path"]), lambda: _installable(f["path"])))
        branches = CARD_FACTS.get(("branches", f["path"]), lambda: chief.request_branches(f["path"]))
        return landing.step(f, _finish_of(f), False) if finish.branch_of(f["id"]) in branches else ""
    except Exception:  # noqa: BLE001 - git or the configuration: this request alone goes to «Done» until the next refresh
        traceback.print_exc(file=sys.stderr)
        return ""


def _with_landing(f: dict) -> dict:
    """A copy of the request whose `landing` is the step it misses now (absent: none), not what is stored. `testing`: its junction
    is being tested, so it does not wait for the user. The stored test stays out: it holds process data (see `_junction_view`).
    A diagram whose check has not ended is `working` (and `verifying`), for everything that counts or lists requests: nothing in it
    waits for the user yet."""
    if f.get("document"):
        f = {**f, **({"status": features.WORKING, "verifying": True} if FEATURES.verifying(f) else {})}
        if f.get("doc"):
            f["doc"] = {k: v for k, v in f["doc"].items() if k not in document_flow.PRIVATE}
    step = _landing_of(f)
    testing = (f.get("junction") or {}).get("state") in junction.TESTING      # also in «Done»: «Integrate…» stays on that card
    state = _land_state(f) if step == landing.INSTALL else ""
    return {**{k: v for k, v in f.items() if k not in ("landing", "junction")}, **({"landing": step} if step else {}), **({"testing": True} if testing else {}),
            **({"land_state": state} if state else {})}


def _in_language(f: dict, lang: str) -> dict:
    """The reasons a diagram's check gives, in the page's language (the rest of a card is translated by the page)."""
    if lang != "pt" or not f.get("document"):
        return f
    doc = {"doc": {**f["doc"], "reason": translate(f["doc"].get("reason", ""), lang)}} if f.get("doc") else {}
    return {**f, **doc, **({"refusal": translate(f["refusal"], lang)} if f.get("refusal") else {})}


def _land_state(f: dict) -> str:
    """How the verification of the project's last install left this request (`landing.outcome`); "" while one is running."""
    st = INSTALLS.status(f["path"])
    return "" if st["busy"] else landing.outcome(f, st["last"])


def _skip_landing(fid: str, step: str) -> dict:
    """The user ends a request without its missing step. How the verification went is read here, never sent by the page."""
    f = next((x for x in FEATURES.list() if x["id"] == fid), None) if step == landing.INSTALL else None
    state = _land_state(f) if f and f.get("path") else ""
    return FEATURES.skip_landing(fid, step, state) if state else FEATURES.skip_landing(fid, step)


def _junction_view(f: dict) -> dict | None:
    """The junction test for the card (`f`: the stored request), saying whether its result still holds for the project as it is now."""
    rec = f.get("junction") or {}
    if not rec.get("run"):
        return None
    entry, error = junction.read_entry(chief.HOME, f["project"])
    now = {} if rec["state"] in junction.TESTING else CARD_FACTS.get(("heads", f["id"]), lambda: junction.heads(f["path"], finish.branch_of(f["id"])))
    return junction.view(rec, now, entry, error)


def _shown(every: list, visible: set, session_id: str) -> tuple:
    """(the requests the dashboard shows, how many closed ones are only in past sessions)."""
    mine = [_with_landing(f) for f in every if f["project"] in visible]
    shown = [f for f in mine if f.get("landing") or f.get("testing") or _in_scope(f, session_id, every)]
    return shown, len(mine) - len(shown)


def _card_extras(f: dict, titles: dict, every=()) -> dict:
    """What a card shows beyond the request itself: the size its plan declares, why its worker failed, the size of the change
    under review, and, once it is closed, what it left in the project's repo. Each is left out when there is nothing to say."""
    out = {}
    work = chief.STATE / "features" / f["id"] / "work"
    n = features.plan_tasks((f.get("artifacts") or {}).get("plan", ""))
    if n is not None:
        out["plan_tasks"] = {"n": n, "max": features.MAX_PLAN_TASKS}
    sp = splitplan.summary((f.get("artifacts") or {}).get("plan", ""))
    if sp:
        out["plan_split"] = sp
    if f.get("held"):          # a dependent part that has not started: the titles of what it still waits for
        by_id = {x["id"]: x for x in every}
        out["held_for"] = [by_id[i]["title"] for i in f.get("follows") or [] if i in by_id and not fanout.is_ready(by_id[i])]
    if f.get("split"):
        out["parts"] = fanout.parts_view(f, every)
        out["split_state"] = fanout.split_state(f, every)
    if f.get("integration") and (f.get("artifacts") or {}).get("build"):
        out["integration_summary"] = prompts_integration.parse_report(f["artifacts"]["build"])
    if f.get("parent") in titles:
        out["parent_title"] = titles[f["parent"]]
    mine = FEATURES.pipeline_view(f)
    out["stages"] = mine["stages"]
    if mine["name"]:
        out["pipeline_name"] = mine["name"]
    if f["status"] == "failed" and f.get("worker_id"):
        said = chief.worker_last_message(f["worker_id"])
        if said:
            out["last_message"] = said
        if f.get("document") and FEATURES.refusal(f["id"]):
            out["refusal"] = FEATURES.refusal(f["id"])
    committed = any(h["event"] == "committed" for h in f["history"])
    if f["status"] in CLOSED and f.get("path") and (work.is_dir() or committed):
        fin = _finish_of(f)
        if fin["worktree"] or fin["exists"]:
            out["finish"] = {**fin, "merged": bool(fin["merged"] and committed), "committed": committed}
    if f.get("landing") == landing.INTEGRATE or f.get("testing") or (out.get("finish") or {}).get("merged") is False:      # its card offers «Integrate…»
        shown = _junction_view(next((x for x in every if x["id"] == f["id"]), {}))
        if shown:
            out["junction"] = shown
    if f.get("landing") == landing.INSTALL:
        p = _project_at(f["path"])
        block = install_block(p, "en") if p else None
        if block:
            out["install"] = block
    if f["status"] not in CLOSED and f["stage"] in ("build", "review") and (work.is_dir() or DEMO):
        diff = CARD_FACTS.get(("diff", f["id"]), lambda: chief.request_diff(work))
        if diff:
            out["diff"] = diff
            warn = CARD_FACTS.get(("diffwarn", f["id"]), lambda: chief.request_change_warnings(work, diff))
            if warn:
                out["diff_warnings"] = warn
    return out


def _scan_sessions() -> list:
    """Recent Claude Code sessions that have no to-do card yet (the demo reads no real session)."""
    if DEMO:
        return []
    known = {i.get("session") for i in PENDING.every() if i.get("session")}
    return sessions.candidates(sessions.scan(chief.load_projects(), limit=4, since_days=14), known,
                               [w.get("id") for w in chief.load_workers()])[:40]


def _add_todo(project: str, session_id: str) -> dict:
    """A to-do card from one session. The text comes from the session's own log, read here: nothing the page sends is stored."""
    s = None if DEMO else sessions.find_session(chief.load_projects(), project, session_id)
    if s is None:
        raise PendingError("session not found")
    return PENDING.add(project, session=session_id, **sessions.todo_from_session(s))


def _end_session() -> dict:
    """Freeze the open session's totals into its record and open a fresh one."""
    _measure_costs()
    sid = SESSIONS.current_id()
    out = SESSIONS.end(report.totals_now(LEDGER.load(), sid))
    rep = _costs_report()
    return {"ended": next(s for s in rep["sessions"] if s["id"] == out["ended"]["id"]), "current": rep["current"]}


def _build_state_uncached() -> dict:
    sess = chief.sessions_checked()
    _look(sess)
    state = chief.full_state(sess or [], with_git=False)
    request_costs = usage.request_costs(LEDGER.load())      # a request's cost is all its workers', across phases and work sessions
    every = FEATURES.list()
    visible = {p["name"] for p in state["projects"]}  # projects in hidden domains appear nowhere
    cur = SESSIONS.current_id()
    shown_requests, earlier = _shown(every, visible, cur)
    # artifacts, questions and answers are read only for the requests the dashboard shows, not for every request ever made
    account_by_worker = {w["id"]: w["account"] for w in state["workers"] if w.get("account")}
    in_scope = [{**f, "worker_account": account_by_worker.get(f["worker_id"], ""), "worker_state": (_live["map"] or {}).get(f["worker_id"], ""), "cost": request_costs.get(f["id"]),
                 "artifacts": FEATURES.artifacts(f["id"]), "questions": FEATURES.questions(f["id"]), "qa": FEATURES.qa_of(f)}
                for f in shown_requests[::-1]]
    titles = {f["id"]: f["title"] for f in every}
    for f in in_scope:
        try:
            f.update(_card_extras(f, titles, every))
        except Exception:  # noqa: BLE001 - these are extras: a git or log problem never hides the card
            traceback.print_exc(file=sys.stderr)
    state["features"] = in_scope
    # the page sends this back: while the cards are the same, the next answer leaves them out (they are most of the payload)
    state["features_hash"] = hashlib.sha1(json.dumps(in_scope, sort_keys=True, ensure_ascii=False).encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    state["earlier_closed"] = earlier
    # the workers' history is this session's: workers still running are always shown, finished ones only if launched in this session
    askers = [w for w in state["workers"] if w["project"] in visible or w["project"] == chief.CURATION_PROJECT]   # the vault's workers ask too
    state["workers"] = [w for w in state["workers"] if w["project"] in visible and (w.get("state") in chief.ACTIVE or w.get("session") == cur)]
    state["pending"] = [x for x in PENDING.list() if x["project"] in visible]
    state["proposals"] = [x for x in PROPOSALS.list() if x["project"] in visible]
    state["claude_ok"] = sess is not None
    state["models"] = chief.models()
    state["vault"] = chief.vault_enabled()
    state["demo"] = DEMO
    state["curation"] = CURATOR.status()
    state["vault_health"] = SANITIZER.status() if chief.vault_enabled() and not DEMO else None
    state["vault_map"] = MAPPER.status() if chief.vault_enabled() and not DEMO else None
    state["plan"] = _plan_block(LEDGER.load())
    state["limits"] = _limited_workers(sess or [], every)
    state["attach"] = {} if DEMO else chief.attach_commands({w["id"] for w in state["workers"]} | {f["worker_id"] for f in in_scope})
    states = _states(sess)
    state["alerts"], fresh = _alerts_now(sess, askers, in_scope, workerask.pending(chief.STATE / "asks", states))
    if chief.vault_enabled() and not DEMO and not trust.is_trusted(chief.VAULT):
        # `claude --bg --add-dir <vault>` is refused until the user trusts it: say so now, not after the first worker has failed
        TRUST.add(chief.VAULT, "Vault", "vault", "Claude Code does not trust the vault folder")
    state["trust"] = [{k: i.get(k, "") for k in ("path", "name", "kind", "reason")} for i in TRUST.items()]
    for a in fresh:                              # said once in the server's terminal too: the dashboard may be closed
        print(f"[alert] {a['kind']}: {a['project']} · {a['title']} ({a['detail']})", file=sys.stderr)
    state["session"] = _session_summary(cur, in_scope)
    state["ui"] = str((APP / "index.html").stat().st_mtime_ns)
    return state


def _alerts_now(sess, workers: list, requests: list, asks: list) -> tuple:
    """(alerts to show, those that are new). While claude cannot be asked every worker reads as finished, so nothing is judged: the last
    alerts stay, less the requests answered since."""
    global _last_alerts
    if sess is None:
        waiting = {a["id"] for a in asks}
        return [a for a in _last_alerts if "ask" not in a or a["ask"]["id"] in waiting], []
    _last_alerts, fresh = ALERTS.update(Alerts.items(workers, requests, asks))
    return _last_alerts, fresh


def _token_ok(query: dict, headers=None) -> bool:
    """The start-up token, from the `X-Token` header (what the page sends) or the `t` parameter (constant-time comparison)."""
    given = (headers.get("X-Token") if headers is not None else "") or query.get("t", [""])[0]
    return secrets.compare_digest(given.encode("utf-8"), TOKEN.encode("utf-8"))


PAGE_CSP = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'"


def settings_view(lang: str) -> dict:
    """What Settings shows. The reasons of the model profiles are kept in English and translated here, each a whole message."""
    snap = settings.snapshot()
    section = snap["profiles"]
    rows = [{**p, "problems": [translate(m, lang) for m in p["problems"]]} for p in section["profiles"]]
    return {**snap, "profiles": {**section, "profiles": rows}}


class Handler(BaseHTTPRequestHandler):
    _lang = "en"

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str, csp: str = PAGE_CSP, extra: tuple = ()) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", csp)
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def _origin_ok(self) -> bool:
        return self.headers.get("Origin", "") in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._send(403, b"host", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            html = (APP / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if u.path == "/logo.svg":
            return self._send(200, (APP / "logo.svg").read_bytes(), "image/svg+xml")
        if u.path == "/manifest.webmanifest":     # «Add to Home screen» on a phone; static, no token (like the logo)
            return self._send(200, (APP / "manifest.webmanifest").read_bytes(), "application/manifest+json")
        if u.path == "/api/state":
            if not _token_ok(parse_qs(u.query), self.headers):
                return self._send(403, b"token", "text/plain")
            self._lang = request_lang(self.headers.get("X-Lang"))
            state, have = build_state(), parse_qs(u.query).get("fh", [""])[0]
            if have and have == state.get("features_hash"):
                state = {**state, "features": None}      # unchanged since the page last asked: it keeps the cards it has
            elif state.get("features"):
                state = {**state, "features": [_in_language(f, self._lang) for f in state["features"]]}
            return self._json(200, state)
        if u.path == "/api/doctor":
            if not _token_ok(parse_qs(u.query), self.headers):
                return self._send(403, b"token", "text/plain")
            return self._json(200, {"checks": chief.doctor_checks()})
        if u.path == "/api/worker/terminal":       # the end of a waiting worker's screen, when what it asks is not known
            q = parse_qs(u.query)
            if not _token_ok(q, self.headers):
                return self._send(403, b"token", "text/plain")
            text = chief.worker_terminal(q.get("id", [""])[0])
            return self._json(200, {"text": text}) if text is not None else self._json(404, {"error": "worker not found"})
        if u.path == "/api/costs":
            if not _token_ok(parse_qs(u.query), self.headers):
                return self._send(403, b"token", "text/plain")
            return self._json(200, _costs_report())
        if u.path == "/api/settings":
            if not _token_ok(parse_qs(u.query), self.headers):
                return self._send(403, b"token", "text/plain")
            self._lang = request_lang(self.headers.get("X-Lang"))
            return self._json(200, settings_view(self._lang))
        if u.path == "/api/phase-models":
            q = parse_qs(u.query)
            if not _token_ok(q, self.headers):
                return self._send(403, b"token", "text/plain")
            if q.get("request"):
                return self._json(*request_models_view(q["request"][0]))
            return self._json(*phase_models_view((q.get("kind") or [""])[0], (q.get("pipeline") or [""])[0]))
        if u.path == "/api/pipelines" or (u.path.startswith("/api/pipelines/") and u.path.count("/") == 3):
            if not _token_ok(parse_qs(u.query), self.headers):
                return self._send(403, b"token", "text/plain")
            self._lang = request_lang(self.headers.get("X-Lang"))
            return self._pipeline_get(u.path)
        if u.path in ("/api/projects", "/api/project", "/api/project/doc"):
            q = parse_qs(u.query)
            if not _token_ok(q, self.headers):
                return self._send(403, b"token", "text/plain")
            self._lang = request_lang(self.headers.get("X-Lang"))
            return self._project_route(u.path, q)
        if u.path.startswith("/document/"):
            return self._document(u.path.split("/")[2:])
        self._send(404, b"not found", "text/plain")

    def _document(self, parts: list) -> None:
        """A generated page, opened by its ticket and only inside the dashboard's iframe: opened on its own it could navigate away."""
        got = TICKETS.lookup(*parts) if len(parts) == 2 and self.headers.get("Sec-Fetch-Dest", "iframe") == "iframe" else None
        file = (got[1] or DOCS.html(got[0], parts[0])) if got else None
        try:
            page = file.read_bytes() if file else None
        except OSError:                      # replaced by a new version just now: the page asks for another ticket
            page = None
        if page is None:
            return self._send(404, b"not found", "text/plain")
        self._send(200, page, "text/html; charset=utf-8", DOC_CSP, (("Referrer-Policy", "no-referrer"),))

    # ---- pipelines (the user's own, in <home>/pipelines): list, read, create, update, delete ----
    PIPELINE_STATUS = {"invalid": 422, "exists": 409, "builtin": 403, "notfound": 404, "inuse": 409}

    def _pipeline_get(self, path: str) -> None:
        try:
            rows = pipelines_store.list_entries(chief.HOME)
            if path == "/api/pipelines":
                used = pipelines_store.usage(FEATURES.list())
                return self._json(200, {"pipelines": [{**r, "used": used.get(r["id"], 0)} for r in rows], "catalog": pipeline_catalog(),
                                        "home_hint": str(pipelines_store.user_dir(chief.HOME))})
            one = pipelines_store.get(chief.HOME, path.rsplit("/", 1)[1])
            return self._json(200, {**one, "used": pipelines_store.usage(FEATURES.list()).get(one["id"], 0)})
        except pipelines_store.StoreError as e:
            self._pipeline_error(e)

    def _pipeline_error(self, e) -> None:
        body = {"error": translate(str(e), self._lang)}
        if e.count:
            body["count"] = e.count
        self._json(self.PIPELINE_STATUS.get(e.code, 400), body)

    def _pipeline_post(self, parts: list, body: dict):
        if parts == ["api", "pipelines"]:
            return pipelines_store.create(chief.HOME, body.get("data"), body.get("forked_from") or None)
        pid, action = parts[2], parts[3]
        if action == "update":
            return pipelines_store.update(chief.HOME, pid, body.get("data"))
        if action == "delete":
            pipelines_store.delete(chief.HOME, pid, FEATURES.list())
            return {"ok": True}
        raise FeatureError("unknown action")

    def _project_route(self, path: str, q: dict) -> None:
        try:
            if path == "/api/projects":
                return self._json(200, {"projects": project_rows()})
            p = find_project(q.get("name", [""])[0])
            if p is None:
                return self._err(404, "document not found" if path == "/api/project/doc" else "project not found")
            if path == "/api/project":
                return self._json(200, {**project_page(p), "docker": docker_block(p, self._lang), "install": install_block(p, self._lang),
                                        "diagrams": diagrams_block(p, self._lang)})
            try:
                root, rel = Path(p["path"]), q.get("path", [""])[0].replace("\\", "/")
                if rel in {d["path"] for d in projectview.list_docs(root)}:     # only what the page lists
                    return self._json(200, projectview.read_doc(root, rel))
            except (ValueError, OSError):
                pass
            return self._err(404, "document not found")
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._err(500, "internal error (see the server console)")

    def _err(self, code: int, msg) -> None:
        """Error for the user, in the language the dashboard asked for (X-Lang header)."""
        self._json(code, {"error": translate(msg, self._lang)})

    def do_POST(self) -> None:
        self._lang = request_lang(self.headers.get("X-Lang"))
        if not (self._host_ok() and self._origin_ok()):
            return self._err(403, "origin not allowed")
        if not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            return self._err(403, "invalid token; reload the page")
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._err(415, "JSON expected")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= MAX_BODY:
                return self._err(413, "empty or too large body")
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("object expected")
        except (ValueError, UnicodeDecodeError):
            return self._err(400, "invalid JSON")
        try:
            result = self._route(urlparse(self.path).path, body)
            invalidate_cache()
            self._json(200, result)
        except pipelines_store.StoreError as e:
            self._pipeline_error(e)
        except (FeatureError, PendingError, ProposalError) as e:
            self._err(404 if isinstance(e, NotFound) else 400, str(e))
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._err(500, "internal error (see the server console)")

    def _pending_action(self, pid: str, action: str):
        if action == "dismiss":
            return PENDING.dismiss(pid)
        item = PENDING.get(pid)
        if action == "resume":
            try:
                chief.open_session(item["project"], item["session"])
            except (ValueError, RuntimeError) as e:
                raise PendingError(str(e)) from e
            return {"ok": True}
        if action == "feature":
            if item["project"] not in {p["name"] for p in chief.load_projects()}:
                raise PendingError("unknown project")
            title, desc = request_from_todo(item, "Falta" if self._lang == "pt" else "Missing")
            path = next(p["path"] for p in chief.load_projects() if p["name"] == item["project"])
            f = FEATURES.create(item["project"], title, desc, None, lang=self._lang, path=path)
            PENDING.dismiss(pid)
            return f
        raise PendingError("unknown action")

    @staticmethod
    def _settings_action(action: str, body: dict):
        """Settings (vault, folders, categories, git hosts): each action validates and saves to projects.json."""
        name, path = str(body.get("name", "")), body.get("path")
        if action == "domain":
            return settings.set_domain(name, body.get("domain"))
        if action == "remote_set":
            return settings.set_remote(name, body.get("remote"))
        if action == "vault":
            return settings.set_vault(path)
        if action == "root_add":
            return settings.add_root(path)
        if action == "root_remove":
            return settings.remove_root(path)
        if action == "ignore_remove":
            return settings.set_ignored(name, False)
        if action == "project_remove":
            n = open_requests(FEATURES.list(), name)
            if n:              # a request must not outlive its project: its next phase could not be launched
                raise FeatureError(f"this project has {n} open request(s): finish or cancel them first")
            return settings.remove_project(name)
        if action == "extra_move":
            return settings.move_extra(name, path)
        if action == "hosts":
            return settings.set_clone_hosts(body.get("hosts"))
        if action == "resume_after_limit":
            return settings.set_resume_after_limit(body.get("on"))
        if action == "account_week":
            return settings.set_account_week(name, body.get("percent"))
        if action == "auto_trust_state":
            out = settings.set_auto_trust_state(body.get("on"))
            _auto_trust_state()
            return out
        if action == "models":              # the requests are held first, then the file: what waits is counted and saved in one go
            with FEATURES.holding():
                return modelsettings.save(body, effect=lambda before, after: FEATURES.queue_effect(before, after, chief.profile_cached))
        if action in ("profile_save", "profile_remove") and DEMO:
            raise FeatureError("model profiles cannot be changed in the demo")
        if action == "profile_save":        # what may take seconds (the server's answer, the open sessions) is asked before anything is held
            draft = profiles.prepare(body)
            with FEATURES.holding():
                return profiles.commit(draft, FEATURES)
        if action == "profile_remove":
            seen = profiles.look()
            with FEATURES.holding():
                return profiles.remove(body, FEATURES, seen)
        if action == "plan_connect":
            return settings.connect_plan()
        if action == "plan_disconnect":
            return settings.disconnect_plan()
        raise FeatureError("unknown action")

    def _route(self, path: str, body: dict):
        """Each group of routes answers its own paths and returns _NO_MATCH for the rest, so the first match wins, in this order."""
        parts = path.strip("/").split("/")
        for group in (self._route_settings_projects, self._route_server, self._route_vault, self._route_inbox_pending, self._route_features):
            result = group(parts, body)
            if result is not _NO_MATCH:
                return result
        raise FeatureError("unknown route")

    def _route_settings_projects(self, parts: list, body: dict):
        if parts[:2] == ["api", "settings"] and len(parts) == 3:
            try:
                return self._settings_action(parts[2], body)
            except ValueError as e:
                raise FeatureError(str(e)) from e
        if parts == ["api", "projects", "clone"]:
            try:
                p = chief.clone_project(body.get("url"), body.get("domain"))
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True, "name": p["name"], "extraction": translate(_onboard(p), self._lang)}
        if parts == ["api", "project", "docker"]:          # «Start» / «Stop» of the project's compose stack (only up -d and stop)
            if DEMO:
                raise FeatureError("Docker services are disabled in the demo")
            p = find_project(str(body.get("name", "")))
            if p is None or not p.get("path"):
                raise FeatureError("project not found")
            try:
                STACKS.start(p["path"], body.get("action"))
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True, "docker": docker_block(p, self._lang)}
        if parts == ["api", "project", "document"]:        # «Diagrams and analysis»: generate, cancel, open
            if DEMO:
                raise FeatureError(DEMO_ANALYSIS)
            p = find_project(str(body.get("name", "")))
            if p is None:
                raise FeatureError("project not found")
            return document_action(p, body, self._lang)
        if parts in (["api", "project", "install"], ["api", "project", "verify"]):      # «Install on this server» and «Verify again»:
            again = parts[2] == "verify"                                                 # plan first, then the confirmed plan only
            if DEMO:
                raise FeatureError("installing is disabled in the demo")
            p = find_project(str(body.get("name", "")))
            if p is None or not p.get("path"):
                raise FeatureError("project not found")
            pl = verify_plan(p, self._lang) if again else install_plan(p, self._lang)
            if body.get("confirm") is not True:
                return {"ok": True, "plan": pl}
            try:
                (INSTALLS.verify if again else INSTALLS.start)(p["path"], pl, body.get("expect"))
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True, "install": install_block(p, self._lang)}
        if parts == ["api", "projects", "new"]:          # a new, empty repo: nothing to extract, the inbox draft asks for the hub
            try:
                p = chief.create_project(body.get("name"), body.get("domain"))
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True, "name": p["name"], "path": p["path"]}
        if parts == ["api", "projects"]:
            try:
                p = chief.add_project(body.get("path"), body.get("domain"), body.get("remote"))
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True, "name": p["name"], "extraction": translate(_onboard(p), self._lang)}
        if parts == ["api", "pipelines"] or (parts[:2] == ["api", "pipelines"] and len(parts) == 4):
            return self._pipeline_post(parts, body)
        return _NO_MATCH

    def _route_server(self, parts: list, body: dict):
        if DEMO and parts == ["api", "demo", "limit"]:        # demo only: pretend a worker hit (or left) a usage limit
            return {"limit": demo_runtime.set_limit(str(body.get("worker", "")), bool(body.get("on", True)), bool(body.get("auto")))}
        if parts in (["api", "server", "stop"], ["api", "server", "restart"]):
            restart = parts[2] == "restart"
            if restart and DEMO:
                raise FeatureError("this is the demo: it deletes its sample folder when it stops, so stop it and start it again by hand")
            threading.Thread(target=_end_server, args=(restart,), daemon=True).start()
            return {"ok": True, "restarting": restart}
        if parts[:2] == ["api", "asks"] and parts[3:] == ["answer"]:         # what a worker asks: allow, refuse or answer that one request
            try:
                workerask.answer(chief.STATE / "asks", parts[2], body)
            except ValueError as e:
                raise FeatureError(str(e)) from e
            return {"ok": True}
        if parts[:2] == ["api", "workers"] and parts[3:] == ["stop"]:
            if not any(w.get("id") == parts[2] for w in chief.load_workers()):
                raise FeatureError("the worker could not be stopped: it may have ended already")
            problem = chief.stop_problem(parts[2])
            if problem:
                raise FeatureError(f"the worker could not be stopped: {problem}")
            return {"ok": True}
        if parts == ["api", "trust", "grant"]:
            return self._trust_grant(body)
        if parts == ["api", "session", "end"]:
            return _end_session()
        return _NO_MATCH

    @staticmethod
    def _trust_grant(body: dict) -> dict:
        if DEMO:
            raise FeatureError("this is the demo: nothing is changed in Claude Code's settings")
        try:
            done = trust.confirm(TRUST, str(body.get("path", "")))
        except trust.TrustError as e:
            raise FeatureError(str(e)) from e
        started = False
        if chief.vault_enabled() and trust.norm(chief.VAULT) == done["path"] and CURATOR.drafts():
            try:
                CURATOR.start(force=True)            # the vault was why the curation was stuck: it goes on by itself
                started = True
            except CurationError:
                pass
        return {**done, "curation_started": started}

    def _route_vault(self, parts: list, body: dict):
        if not (parts[:2] == ["api", "vault"] and not DEMO and chief.vault_enabled()):
            return _NO_MATCH
        try:
            if parts == ["api", "vault", "map"]:
                return {"ok": True, **MAPPER.start(force=True)}
            if parts == ["api", "vault", "check"]:
                return {"ok": True, **SANITIZER.start(force=True)}
            if len(parts) == 5 and parts[2] == "findings" and parts[4] in ("apply", "accept", "dismiss", "fix"):
                out = getattr(SANITIZER, parts[4])(parts[3])
                return {"ok": True, **(out or {})}
        except (SanitizeError, MapError) as e:
            raise FeatureError(str(e)) from e
        return _NO_MATCH

    def _route_inbox_pending(self, parts: list, body: dict):
        if parts == ["api", "inbox", "curate"]:
            if not chief.vault_enabled():
                raise PendingError("no vault configured")
            try:
                CURATOR.start(force=True)
            except CurationError as e:
                raise PendingError(str(e)) from e
            return {"ok": True}
        if parts[:2] == ["api", "proposals"] and len(parts) == 4 and parts[3] == "dismiss":
            return PROPOSALS.dismiss(parts[2])            # accepting needs no call: the dashboard opens the new-request dialog and then dismisses
        if parts == ["api", "pending", "scan"]:
            return {"sessions": _scan_sessions()}
        if parts == ["api", "pending", "add"]:
            return _add_todo(str(body.get("project", "")), str(body.get("session", "")))
        if parts[:2] == ["api", "pending"] and len(parts) == 4:
            return self._pending_action(parts[2], parts[3])
        return _NO_MATCH

    def _route_features(self, parts: list, body: dict):
        if parts[:2] != ["api", "features"]:
            return _NO_MATCH
        if len(parts) == 2:
            paths = {p["name"]: p["path"] for p in chief.load_projects()}
            if body.get("project") not in paths:
                raise FeatureError("unknown project")
            chosen = body.get("phase_models")
            _check_menu_models(chosen)
            return FEATURES.create(body["project"], str(body.get("title", "")), str(body.get("desc", "")),
                                   body.get("model") or None, lang=self._lang, kind=str(body.get("kind") or "feature"),
                                   autopilot=body.get("autopilot") is True, path=paths[body["project"]],
                                   parent=str(body.get("parent") or ""), pipeline=str(body.get("pipeline") or ""),
                                   phase_models=chosen)
        if len(parts) == 4:
            return self._feature_action(parts[2], parts[3], body, self._lang)
        return _NO_MATCH

    @staticmethod
    def _feature_action(fid: str, action: str, body: dict, lang: str = "en"):
        out = Handler._feature_result(fid, action, body, lang)
        if isinstance(out, dict) and out.get("document"):
            out = _with_landing(out)
        return {k: v for k, v in out.items() if k != "junction"} if isinstance(out, dict) else out      # process data: see `_with_landing`

    @staticmethod
    def _feature_result(fid: str, action: str, body: dict, lang: str):
        simple = {"approve": lambda: FEATURES.approve(fid),
                  "revise": lambda: FEATURES.revise(fid, str(body.get("comment", ""))),
                  "fix": lambda: FEATURES.request_fixes(fid, str(body.get("comment", "")), selected=bool(body.get("selected"))),
                  "ask": lambda: FEATURES.ask(fid, str(body.get("question", ""))),
                  "retry": lambda: FEATURES.retry(fid),
                  "cancel": lambda: FEATURES.cancel(fid),
                  "start-now": lambda: FEATURES.start_now(fid),
                  "recreate": lambda: FEATURES.recreate(fid),
                  "verify-again": lambda: FEATURES.verify_again(fid),
                  "land-skip": lambda: _skip_landing(fid, str(body.get("step", ""))),
                  "kind": lambda: FEATURES.set_kind(fid, str(body.get("kind", ""))),
                  "models": lambda: _set_request_models(fid, body.get("phase_models"))}
        if action in simple:
            return simple[action]()
        if action in ("cleanup", "integrate", "junction-cancel"):
            only = lambda *names: {k: True for k in names if body.get(k) is True}      # noqa: E731 - nothing else counts as a yes
            global CARD_FACTS
            try:
                if action == "cleanup":
                    return FEATURES.cleanup(fid, force=body.get("force") is True)
                if action == "junction-cancel":
                    return FEATURES.cancel_junction(fid)
                if body.get("confirm") is True:              # the click that authorises the plan the user was shown
                    return FEATURES.integrate(fid, body.get("expect") if isinstance(body.get("expect"), dict) else {}, **only("anyway"))
                return {"plan": _translated_plan(FEATURES.integrate_plan(fid, **only("again", "anyway")), lang)}
            finally:
                CARD_FACTS = projectpage.TtlCache(ttl_s=30)        # what the card says about git is out of date now
                invalidate_cache()                                 # also when it failed: the card shows why at once
        return _NO_MATCH


def _reconcile() -> None:
    """Requests and workers follow their project when its name changes (a vault note was created or renamed)."""
    projects = chief.load_projects()
    if FEATURES.reconcile(projects) + (0 if DEMO else chief.reconcile_workers(projects)):
        invalidate_cache()


COST_EVERY = 6                     # the costs are measured every 6th tick (a minute): reading the logs is the expensive part
ticks = {"n": 0}


def _check_menu_models(chosen) -> None:
    """A per-phase choice must be a model the dashboard offers (the menu, model profiles included)."""
    if isinstance(chosen, dict) and any(m and m not in chief.models() for m in chosen.values()):
        raise FeatureError("unknown model: choose one from the list")


def _set_request_models(fid: str, chosen) -> dict:
    _check_menu_models(chosen)
    return FEATURES.set_phase_models(fid, chosen)


def request_models_view(fid: str) -> tuple:
    """(status, body) for an open request's «Models per phase»: its phases with their defaults, and what it chose."""
    try:
        steps, kind, model, chosen = FEATURES.phase_choices(fid)
    except FeatureError:
        return 404, {"error": "feature not found"}
    return 200, {"phases": chief.phase_defaults(steps, kind), "models": chief.models(), "model": model, "chosen": chosen}


def phase_models_view(kind: str, pipeline: str) -> tuple:
    """(status, body) for «+ New request»: each worker phase of the chosen type (or of one of the user's pipelines) with its
    default model and where it comes from, and the models that may be chosen."""
    try:
        if pipeline:
            if not pipelines.PIPELINE_ID.match(pipeline):
                return 404, {"error": "pipeline not found"}
            one = pipelines_store.get(chief.HOME, pipeline)
            if one["origin"] != "user" or not one["valid"]:
                return 404, {"error": "pipeline not found"}
            steps, kind = one["data"].get("steps") or [], one["data"].get("kind", "")
        else:
            if kind not in prompts_kinds.KINDS:
                return 404, {"error": "unknown type"}
            steps = pipelines.load(pipelines.builtin_dir() / f"{kind}.json", builtin=True).steps
    except pipelines_store.StoreError:
        return 404, {"error": "pipeline not found"}
    return 200, {"phases": chief.phase_defaults(steps, kind), "models": chief.models()}


USAGE_EVERY_S = 300
_USAGE = {"at": None, "thread": None}


def _refresh_usage() -> None:
    """Every few minutes, in a thread of its own (it takes seconds): the percentages of each Claude account."""
    running, last = _USAGE["thread"], _USAGE["at"]
    if DEMO or not chief.accounts.load(chief.CFG) or (running and running.is_alive()) or (last and time.monotonic() - last < USAGE_EVERY_S):
        return
    _USAGE.update(at=time.monotonic(), thread=threading.Thread(target=chief.refresh_usage, daemon=True))
    _USAGE["thread"].start()


def _retry_api_errors() -> None:
    """Start again what an API error stopped, once its wait is over. The sessions are read again first (without the requests' lock): a
    background task may have woken the worker up since the last look."""
    if not FEATURES.api_retry_due():
        return
    with _live_lock:
        _look(chief.sessions_checked())
    FEATURES.retry_api_errors()
    invalidate_cache()


def _ticker() -> None:
    """Advance the features (automatic review, fixes, commit) even with the dashboard closed."""
    while True:
        time.sleep(TICK_S)
        try:
            SESSIONS.heartbeat()
            _refresh_usage()
            if chief.CFG.get("resume_after_limit", True):
                FEATURES.switch_accounts()              # another Claude account is free: no need to wait for the reset
                FEATURES.auto_resume()
            else:
                FEATURES.switch_accounts(only_reserve=True)     # what is kept for the user is kept anyway
            _retry_api_errors()
            chief.refresh_health()                      # model profiles' servers: probed here, outside any lock
            FEATURES.start_queued()                     # phases waiting for a model profile's free slot (e.g. one local Qwen)
            FEATURES.release_held()                     # dependent parts whose earlier parts are ready start now
            FEATURES.maybe_integrate()                  # a fanned-out request whose parts are all ready: one integration request
            FEATURES.remove_integration_worktrees()
            FEATURES.remove_sources()                   # the copies of the code of the diagrams' requests that are closed
            ticks["n"] += 1
            if ticks["n"] % COST_EVERY == 0:
                _reconcile()
                _measure_costs()
            build_state()
            if DOCRUN:
                DOCRUN.poke()                           # a diagram just delivered is checked now
            if not DEMO and chief.vault_enabled():
                ONBOARD.tick()
                CURATOR.tick()
                SANITIZER.note_closed([f for f in FEATURES.list() if not f.get("document")])       # a diagram leaves nothing in the vault
                SANITIZER.tick()
                last = (CURATOR.status().get("last") or {}).get("at")
                if _MAP_SEEN["curation"] is not None and last != _MAP_SEEN["curation"]:
                    MAPPER.poke()                       # a curation finished: its links may have changed
                _MAP_SEEN["curation"] = last
                MAPPER.tick()
        except (Exception, SystemExit):  # noqa: BLE001 - the ticker must never die (a library that calls sys.exit included)
            traceback.print_exc(file=sys.stderr)


SERVER = None          # the listening server, so a click on the dashboard can stop or restart it
LOG_MAX = 1_000_000


def _detached(argv: list, log) -> subprocess.Popen:
    """Start a process that outlives this one and shows no window (on Windows no console, elsewhere its own session)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    extra = {"creationflags": flags} if os.name == "nt" else {"start_new_session": True}
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, **extra)


def _server_argv(drop=("--background",)) -> list:
    return [sys.executable, str(Path(__file__).resolve()), *[a for a in sys.argv[1:] if a not in drop]]


def _server_log():
    """Where a server without a window writes what it would have printed (`<home>/server.log`, cut when it gets large)."""
    if DEMO and not os.environ.get("CHIEF_SERVER_LOG"):     # the demo's folder is deleted when it exits: nothing to keep there
        return open(os.devnull, "w")
    path = Path(os.environ.get("CHIEF_SERVER_LOG") or Path(chief.HOME) / "server.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > LOG_MAX:
        path.write_text("", encoding="utf-8")
    return open(path, "a", encoding="utf-8")


SERVICE_RESTART_EXIT = 75          # EX_TEMPFAIL: under a service manager a restart is an exit it restarts (Restart=always|on-failure)
_EXIT = {"code": 0}


def _supervised() -> bool:
    """Run by systemd (it sets INVOCATION_ID for a unit). There the unit starts the server again, and a copy started by the server
    itself would fight it for the port; with the unit's KillMode=process the workers' Claude Code daemon survives the restart."""
    return bool(os.environ.get("INVOCATION_ID"))


def _end_server(restart: bool) -> None:
    """Stop listening (once the response has gone out) and, for a restart, start the same server again without a window. The new one
    is started FIRST and waits for this process to exit (CHIEF_WAIT_PID), because nothing of this module can be relied on once the
    main thread has finished. Workers that are running are separate Claude Code sessions: they carry on, and the next server picks
    them up."""
    time.sleep(0.5)
    if SERVER is None:
        return
    if restart and _supervised():
        _EXIT["code"] = SERVICE_RESTART_EXIT
    elif restart:
        os.environ["CHIEF_WAIT_PID"] = str(os.getpid())
        with _server_log() as log:
            _detached(_server_argv(), log)
    SERVER.shutdown()
    SERVER.server_close()


def _background() -> None:
    """`--background`: start the dashboard without a window and return at once; it is stopped from the dashboard (⚙ Settings)."""
    with _server_log() as log:
        proc = _detached(_server_argv(), log)
    for _ in range(40):
        info = control.read(chief.STATE)
        if info and info.get("pid") == proc.pid:
            print(f"Chief of Staff started in the background (no window): http://127.0.0.1:{info['port']}\n"
                  "Stop or restart it from ⚙ Settings → Server in the dashboard. What it prints goes to " + str(Path(chief.HOME) / "server.log"))
            return
        time.sleep(0.5)
    print("The server was started but has not answered yet: see " + str(Path(chief.HOME) / "server.log"))


def main() -> None:
    global PORT, SERVER
    ap = argparse.ArgumentParser()
    ap.add_argument("--background", action="store_true", help="start without a window and return; stop it from the dashboard's Settings")
    ap.add_argument("--port", type=int, default=demo.DEMO_PORT if DEMO else PORT)
    ap.add_argument("--demo", action="store_true", help="sample data and a simulated Claude Code (nothing real runs)")
    ap.add_argument("--home", help="folder with the user's data (default: CHIEF_HOME or the per-user data folder)")
    args = ap.parse_args()
    PORT = args.port
    if args.background:
        return _background()
    try:
        home.ensure(chief.HOME)     # create the data folder, import old in-tree data, migrate older schemas
    except home.HomeError as e:
        sys.exit(str(e))
    try:
        SESSIONS.ensure()             # a session is always open while the server runs
        FEATURES.publish_approved()   # specs and plans approved before the archive existed (once per document)
        _reconcile()                  # requests from before a project's folder was kept learn it now
    except Exception:  # noqa: BLE001 - archiving is an extra: it never prevents startup
        traceback.print_exc(file=sys.stderr)
    srv = SERVER = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:                              # only now: a second server on a busy port must not touch the tests of the one that is running
        FEATURES.recover_junctions()
    except Exception:  # noqa: BLE001 - a test left half-way never prevents startup
        traceback.print_exc(file=sys.stderr)
    try:
        if RUNS:
            RUNS.recover()
    except Exception:  # noqa: BLE001 - nor does a code analysis left half-way
        traceback.print_exc(file=sys.stderr)
    try:
        if DOCRUN:
            DOCRUN.recover()
    except Exception:  # noqa: BLE001 - nor the check of a diagram
        traceback.print_exc(file=sys.stderr)
    try:
        if not DEMO:
            profiles.rewrite_all()    # before the ticker launches anything: a worker reads its profile's file when it starts
    except Exception:  # noqa: BLE001 - nor do the model profiles' files
        traceback.print_exc(file=sys.stderr)
    control.announce(chief.STATE, PORT, TOKEN)      # lets `chief.py requests | approve | ask` find this server
    atexit.register(control.withdraw, chief.STATE)
    print(f"Chief of Staff at http://127.0.0.1:{PORT}  (Ctrl+C to stop)\nData folder: {chief.HOME}"
          + ("\nDEMO MODE: sample data, simulated workers; the folder is deleted on exit." if DEMO else ""))
    threading.Thread(target=_ticker, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    if _EXIT["code"]:
        sys.exit(_EXIT["code"])


if __name__ == "__main__":
    main()
