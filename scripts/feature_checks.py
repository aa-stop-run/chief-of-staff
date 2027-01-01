"""The automatic checks of a request (independent plan validation and review): what happens after a check step, applied on the
engine's decision. `Features` inherits these methods; the shared names (statuses, FeatureError) live here so both import cleanly."""
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import engine
import fanout
import gates
import prompt_refs
import splitplan
from gates import parse_review

PLAN_REVIEW = "plan-review.md"   # independent plan validation (a sub-step of the plan phase)
CONCEPT_REVIEW = "concept-review.md"   # independent concept validation (a sub-step of the concept phase)
# The checks that run inside a phase of their own «parent» (the request stays on the parent's stage while the validator works):
# each keeps its state under `state` ({checking, fixes, retries, rev}), its artifact and the names it logs under.
SUBCHECKS = {
    "plan-validation": {"parent": "plan", "artifact": PLAN_REVIEW, "state": "pv", "stem": "plan-review", "slug": "validate-plan",
                        "start": "plan validation", "failed": "plan validation failed", "feedback": "FEEDBACK_PLAN"},
    "concept-validation": {"parent": "concept", "artifact": CONCEPT_REVIEW, "state": "cv", "stem": "concept-review", "slug": "validate-concept",
                           "start": "concept validation", "failed": "concept validation failed", "feedback": "FEEDBACK_CONCEPT"}}
SUBCHECK_OF = {c["parent"]: ph for ph, c in SUBCHECKS.items()}      # parent stage -> the check that validates it
WORKING, AWAITING, FAILED, DONE, CANCELLED = "working", "awaiting", "failed", "done", "cancelled"
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")   # most serious first


class FeatureError(Exception):
    pass


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


COMMIT_TYPES = {"fix": "fix", "maintenance": "chore"}        # conventional-commit type per kind of request; anything else is «feat»


def commit_message(f: dict, verdict: str) -> str:
    """The message of the pipeline's commit: the conventional type follows the kind of request."""
    kind = COMMIT_TYPES.get(f.get("kind", "feature"), "feat")
    return f"{kind}: {f['title']}\n\nRequest {f['id']}. Independent review: {verdict}."


def _slug(s: str) -> str:
    plain = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")      # «correção» -> «correcao»
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:40] or "feature"


# Why the reviewer's tests were not confirmed (history note), by gate code.
GATE_REASONS = {"diverged": "the reviewer's numbers do not match the report's",
                "notrun": "the reviewer could not run the full suite", "regress": "the reviewer reported regressions"}
# History events of a check step, by its phase (the names the dashboard and the old data already use).
CHECK_EVENTS = {
    "review": {"gate": "reviewer's tests not confirmed", "limit": "automatic fixes limit", "fixes_failed": "automatic fixes failed",
               "no_verdict": "review without verdict", "repeated": "review repeated", "read": "read the review and decide"},
    "plan-validation": {"ok": "plan validated", "fixes": "plan fixes", "limit": "plan fixes limit", "fixes_failed": "plan fixes failed",
                        "no_verdict": "validation without verdict", "repeated": "validation repeated", "read": "read the plan and decide"},
    "concept-validation": {"ok": "concept validated", "fixes": "concept fixes", "limit": "concept fixes limit", "fixes_failed": "concept fixes failed",
                           "no_verdict": "concept validation without verdict", "repeated": "concept validation repeated",
                           "read": "read the concept and decide"}}


class CheckFlow:
    def _begin_check(self, fs: list, f: dict, step: dict) -> None:
        if step.get("phase") in SUBCHECKS:
            self._begin_subcheck(fs, f, step["phase"])
            return
        before = f["stage"]
        f["stage"] = step["phase"]
        self._log(f, "automatic review", f["stage"])
        try:
            self._start(fs, f, "")
        except FeatureError as e:   # stays waiting on the report: the “Send to review” button keeps working
            f["stage"], f["status"] = before, AWAITING
            self._log(f, "automatic review failed", before, str(e))

    # ---- independent validation of a phase (the plan, the concept): phase -> validator -> (fixes -> validator)* -> user ----
    @staticmethod
    def _sv(f: dict, phase: str) -> dict:
        """The state of the sub-check `phase` (`pv` for the plan validation, `cv` for the concept validation)."""
        return f.setdefault(SUBCHECKS[phase]["state"], {"checking": False, "fixes": 0, "retries": 0, "rev": 0})

    def _pv(self, f: dict) -> dict:
        return self._sv(f, "plan-validation")

    @staticmethod
    def _checking(f: dict):
        """The sub-check that is running now (its phase name), or None."""
        return next((ph for ph, c in SUBCHECKS.items() if (f.get(c["state"]) or {}).get("checking")), None)

    def _begin_subcheck(self, fs: list, f: dict, phase: str) -> None:
        step = self._step_by_phase(f, phase)
        self._sv(f, phase)
        self._rounds(f).pop(f"{step['id']}:unknown", None)
        self._mirror(f)
        try:
            self._start_subcheck(fs, f, phase)
        except FeatureError as e:   # the phase waits for the user, without validation
            self._sv(f, phase)["checking"] = False
            self._log(f, SUBCHECKS[phase]["failed"], SUBCHECKS[phase]["parent"], str(e))

    def _start_subcheck(self, fs: list, f: dict, phase: str) -> None:
        cfg = SUBCHECKS[phase]
        ready, model = self._model_or_wait(fs, f, phase, "")
        if not ready:                    # queued: `Features.start_queued` calls this again when its model can take it
            return
        d = self._dir(f["id"])
        sv = self._sv(f, phase)
        old, moved = d / cfg["artifact"], None
        if old.is_file():
            sv["rev"] = sv.get("rev", 0) + 1
            while (d / f"{cfg['stem']}.v{sv['rev']}.md").exists():      # never over an archive that is already there
                sv["rev"] += 1
            moved = d / f"{cfg['stem']}.v{sv['rev']}.md"
            old.replace(moved)
        step = self._step_by_phase(f, phase)
        task = prompt_refs.render(step["prompt"]["ref"], self._lang(f), {
            "title": f["title"], "fid": f["id"], "project": f["project"], "desc": f["desc"], "dir": d,
            "note_lang": self._note_lang, "part": bool(f.get("part"))})
        try:
            w = self._spawn(f, phase, task, [str(d)], f"{_slug(f['title'])[:30].strip('-')}-{cfg['slug']}", model=model)
        except Exception as e:
            if moved:
                moved.replace(old)
            raise FeatureError(f"could not launch the validator: {e}") from e
        self._tag(w, f, phase)
        f.pop("queued", None)
        previous = f["worker_id"]
        sv["checking"] = True
        f.update(status=WORKING, worker_id=w["id"], worker_name=w.get("name", ""), step=step["id"])
        if previous and previous != w["id"]:
            self._release(previous)
        self._log(f, cfg["start"], cfg["parent"], w.get("name", ""))

    # ---- after a check step (the independent review or plan validation): the engine decides, this applies it ----
    def _gate_codes(self, f: dict, step: dict) -> list:
        """The step's catalogue gates; there is code (and so tests to confirm) only when the request's worktree exists."""
        d = self._dir(f["id"])
        return engine.gate_codes(step, gates.GateCtx(d, (d / "work").is_dir()))

    def _after_check(self, fs: list, f: dict, step: dict) -> None:
        ev = CHECK_EVENTS.get(step.get("phase"), CHECK_EVENTS["review"])
        phase = step.get("phase")
        plan_check = phase == "plan-validation"
        sub = phase in SUBCHECKS               # a validation of the plan or of the concept (not the review of the code)
        path = self._dir(f["id"]) / step["artifact"]
        if plan_check:
            self._merge_split_findings(f, path)
        verdict, counts = parse_review(path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "")
        if sub and verdict != "unknown" and self._validation_back(fs, f, step, counts, path, ev):
            return
        left = bool(plan_check and self._serious(step, counts, self._polish))   # findings you should see before the plan is built
        if sub and verdict == "blocked" and not (counts["CRITICAL"] or counts["HIGH"]) and (counts["MEDIUM"] or counts["LOW"]):
            verdict = "reserves"             # only minor findings: they inform the user, they do not send the work back
        why, codes = "no recognisable verdict", []
        if verdict in ("approved", "reserves"):
            codes = [c for c in self._gate_codes(f, step) if c != "ok"]
            if "missing" in codes:     # a review without the “Tests” section with the real result is repeated
                why = "the review has no “Tests” section with the full-suite result"
        if not sub and verdict != "unknown" and not {"missing", "unknown"} & set(codes) and self._serious(step, counts):
            if self._fix_until_clean(fs, f, step, counts, path):      # also when the tests were not confirmed: the findings go first
                return
            if verdict == "blocked":                                  # the rounds are used, whatever the verdicts were: the user decides
                self._log(f, ev["limit"], f["stage"], "no rounds left: it is up to you")
                return
        d = self._pipe(f)[1].on_check(f, step, verdict, codes)
        self._mirror(f)
        blocking = [c for c in codes if c in engine.BLOCKING_GATES]
        stage = f["stage"]
        retry = d.kind == "launch" and d.step == step["id"]
        if sub and not retry:
            self._sv(f, phase)["checking"] = False
        if d.kind == "await":
            if blocking:     # the reviewer did not confirm the tests: nothing is committed automatically
                self._log(f, ev["gate"], stage, f"{GATE_REASONS[blocking[0]]}: {ev['read']}")
            elif verdict == "blocked":
                n = ((step.get("on") or {}).get("blocked") or {}).get("max_rounds", 0)
                self._log(f, ev["limit"], stage, f"{n} rounds without approval: it is up to you")
            else:
                reason = why if why.startswith("the review") else "could not read a verdict"
                self._log(f, ev["no_verdict"], stage, f"{reason}: {ev['read']}")
            if plan_check:
                self._autopilot(fs, f, validated=False)
        elif retry:
            self._log(f, ev["repeated"], stage, "no recognisable verdict" if sub else why)
            try:
                if sub:
                    self._start_subcheck(fs, f, phase)
                else:
                    self._start(fs, f, "")
            except FeatureError as e:
                if sub:
                    self._sv(f, phase)["checking"] = False
                self._log(f, ev["no_verdict"], stage, str(e))
        elif d.kind == "launch":
            self._send_back(fs, f, step, sub, path, ev)
        else:
            if d.action == "commit_worktree":
                if not self._tests_compared(f):
                    self._log(f, "tests not compared", "review",
                              "the report has no «FINAL RESULT» line: the reviewer's numbers were not compared with the implementer's")
                self._commit(f, verdict)
            if sub:
                self._log(f, ev["ok"], stage, "approved" if verdict == "approved" else "with reservations")
            if plan_check:
                self._autopilot(fs, f, validated=not left)

    def _serious(self, step: dict, counts: dict, rule=None) -> "tuple | None":
        """(severity, rounds, the severities that go back, how many findings) when the check has findings that must go back to the
        worker by themselves; None when there are none, it is off, or the check has no fix loop. The validations of the concept and the
        plan have a rule of their own (`validation_until_clean`), softer than the review's (`review_until_clean`). `rule`: another one."""
        rule = rule or (self._polish_checks if step.get("phase") in SUBCHECKS else self._polish)
        cfg = rule() if rule else None
        if not cfg or cfg[0] not in SEVERITIES or not isinstance(cfg[1], int) or cfg[1] <= 0:
            return None
        if not (((step.get("on") or {}).get("blocked") or {}).get("goto")):
            return None                          # a check without a fix loop (a publication, a promotion) is never sent back
        worse = SEVERITIES[:SEVERITIES.index(cfg[0]) + 1]
        found = sum(counts.get(s, 0) for s in worse)
        return (cfg[0], cfg[1], worse, found) if found else None

    def _validation_back(self, fs: list, f: dict, step: dict, counts: dict, path: Path, ev: dict) -> bool:
        """The validation of a plan or a concept listed serious findings: whatever its verdict, they go back to the worker and it is
        validated again, up to the configured rounds; then the user decides. True when this settled the check."""
        serious = self._serious(step, counts)
        if not serious:
            return False
        sev, limit, worse, found = serious
        stage, r, key = f["stage"], self._rounds(f), f"{step['id']}:clean"
        self._sv(f, step["phase"])["checking"] = False
        if r.get(key, 0) >= limit or self._pipe(f)[1]._total_exhausted(f):
            self._log(f, ev["limit"], stage, f"{found} finding(s) at {sev} or above after {r.get(key, 0)} round(s): it is up to you")
            if step["phase"] == "plan-validation":
                self._autopilot(fs, f, validated=False)
            return True
        r[key] = r.get(key, 0) + 1
        self._mirror(f)
        self._log(f, ev["fixes"], stage, f"{found} finding(s) at {sev} or above: round {r[key]} of {limit}")
        try:
            self._start(fs, f, self._prompts(f).FEEDBACK_VALIDATION.format(path=path, severities=", ".join(worse)))
        except FeatureError as e:
            self._log(f, ev["fixes_failed"], stage, str(e))
        return True

    def _fix_until_clean(self, fs: list, f: dict, step: dict, counts: dict, path: Path) -> bool:
        """A review that lists findings at or above the configured severity, whatever its verdict, sends them back to the implementer
        (`<step>:clean`), so the user only sees the work once it is clean or the rounds are used. True when they went back. The
        rounds of a BLOCKED verdict count too: one limit for the review."""
        serious = self._serious(step, counts)
        if not serious:
            return False
        sev, limit, worse, found = serious
        r, key = self._rounds(f), f"{step['id']}:clean"
        used = r.get(key, 0) + r.get(f"{step['id']}:blocked", 0)
        if used >= limit or self._pipe(f)[1]._total_exhausted(f):
            self._log(f, "still not clean", f["stage"], f"{found} finding(s) at {sev} or above after {used} round(s): it is up to you")
            return False
        r[key] = r.get(key, 0) + 1
        self._mirror(f)
        self._log(f, "fixing until clean", f["stage"], f"{found} finding(s) at {sev} or above: round {used + 1} of {limit}")
        feedback = self._prompts(f).FEEDBACK_CLEAN.format(review=path, severities=", ".join(worse))
        try:
            self._send_fixes(fs, f, "", automatic=True, feedback=feedback)
        except FeatureError as e:
            f["stage"] = step["phase"]
            self._log(f, CHECK_EVENTS["review"]["fixes_failed"], step["phase"], str(e))
        return True

    def _merge_split_findings(self, f: dict, review: Path) -> None:
        """The server checks the plan's split block itself (ids, overlap, files): its findings are added to the validator's review,
        so a structurally bad split is blocked whatever the validator said. Nothing happens without a review file or a split."""
        plan = self._dir(f["id"]) / "plan.md"
        if not review.is_file() or not plan.is_file() or not fanout.kind_allows(f):
            return
        sp = splitplan.parse_split(plan.read_text(encoding="utf-8", errors="replace"))
        if sp is None:
            return
        files = splitplan.repo_files(f.get("path", ""))
        # without a readable repo every file would look unknown: that finding only makes sense when the file list exists
        findings = [x for x in splitplan.check_split(sp, files) if files or x["code"] != "unknown-file"]
        if findings:
            text = review.read_text(encoding="utf-8", errors="replace")
            merged = splitplan.merge_review(text, findings, f.get("lang", "en"))
            if merged != text:
                review.write_text(merged, encoding="utf-8")

    def _send_back(self, fs: list, f: dict, step: dict, sub: bool, path: Path, ev: dict) -> None:
        """A check blocked the work: its findings go back to the step it names (an automatic round)."""
        if sub:
            cfg = SUBCHECKS[step["phase"]]
            self._log(f, ev["fixes"], f["stage"], f"the validator blocked the {cfg['parent']}")
            try:
                self._start(fs, f, getattr(self._prompts(f), cfg["feedback"]).format(path=path))
            except FeatureError as e:
                self._log(f, ev["fixes_failed"], f["stage"], str(e))
            return
        try:
            self._send_fixes(fs, f, "", automatic=True)
        except FeatureError as e:
            f["stage"] = step["phase"]
            self._log(f, ev["fixes_failed"], step["phase"], str(e))

    def _commit(self, f: dict, verdict: str) -> None:
        """The commit only happens here, after a review that passes (the implementer leaves the work uncommitted)."""
        work = self._dir(f["id"]) / "work"
        if not self._committer or not work.is_dir():
            self._log(f, "nothing to commit", "review", "no code worktree")
            return
        try:
            ok, info = self._committer(work, commit_message(f, verdict))
        except Exception as e:  # noqa: BLE001 - the commit is an extra: it never brings the feature down
            ok, info = False, str(e)
        f["commit"] = {"ok": bool(ok), "at": _now()}      # D4 of the split plan reads this: «ready» = committed by the pipeline
        self._log(f, "committed" if ok else "commit failed", "review", info)
