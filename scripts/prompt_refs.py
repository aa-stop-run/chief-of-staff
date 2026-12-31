"""Built-in prompts, by key `builtin:<kind>.<phase>`: the pipelines' JSON files point here, the text stays in the prompts*.py
modules. `render` produces exactly what `Features._task` / the plan validation launch produced before pipelines were data."""
from pathlib import Path

import re

import fanout
import prompts
import prompts_kinds
import prompts_pt

ARTIFACT = {"concept": "concept.md", "spec": "spec.md", "plan": "plan.md", "build": "report.md", "review": "review.md"}
QUESTIONS_FILE = "questions.json"
PLAN_REVIEW = "plan-review.md"
CONCEPT_REVIEW = "concept-review.md"
PHASES = ("concept", "spec", "plan", "build", "review", "plancheck", "conceptcheck")
MAX_PLAN_TASKS = 12   # above this many ordered steps the planner plans a first part and the validator proposes a split


def _module(lang: str):
    return prompts if lang == "en" else prompts_pt


def refs() -> tuple:
    """Every key that exists: each kind's phases, and `plancheck` for the kinds that validate a plan."""
    out = []
    for kind, stages in prompts_kinds.KIND_STAGES.items():
        out += [f"builtin:{kind}.{s}" for s in stages]
        if "concept" in stages:
            out.append(f"builtin:{kind}.conceptcheck")
        if "plan" in stages and kind not in ("release",):
            out.append(f"builtin:{kind}.plancheck")
    return tuple(out)


REFS = refs()


_FINDING = re.compile(r"^\s*[-*]\s+\*\*\[(CRITICAL|HIGH|MEDIUM|LOW)\]", re.M)
MAX_RESERVATIONS = 6


def open_findings(review: str) -> list:
    """The findings of a validation, one line each (at most MAX_RESERVATIONS, the most serious first, each cut short)."""
    rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    lines = [ln.strip() for ln in (review or "").splitlines() if _FINDING.match(ln)]
    lines.sort(key=lambda ln: rank[_FINDING.match(ln).group(1)])
    return [ln if len(ln) <= 300 else ln[:299] + "…" for ln in lines[:MAX_RESERVATIONS]]


def spec_ref(kind: str, lang: str, d: Path):
    """The spec's path; kinds without a spec say the requirement is the user's request."""
    return d / ARTIFACT["spec"] if kind in ("feature", "fix") else prompts_kinds.NO_SPEC[lang]


def render(ref: str, lang: str, ctx: dict) -> str:
    """ctx: title, fid, project, desc, dir (Path of the request's artifacts), rev (artifact version counter of the phase),
    feedback, note_lang, has_vault; for a diagram also document (its kind, subject and commit) and command (what its worker runs)."""
    if ref not in REFS:
        raise KeyError(f"unknown prompt reference: {ref}")
    kind, phase = ref[len("builtin:"):].split(".")
    P, d = _module(lang), Path(ctx["dir"])
    if phase == "conceptcheck":
        return P.language_rule(ctx["note_lang"]) + P.CONCEPTCHECK.format(
            title=ctx["title"], fid=ctx["fid"], project=ctx["project"], desc=ctx["desc"], concept=d / ARTIFACT["concept"],
            out=d / CONCEPT_REVIEW) + P.BRIEF
    if phase == "plancheck":
        base = P.language_rule(ctx["note_lang"]) + P.PLANCHECK
        extra = prompts_kinds.EXTRA.get((lang, kind, "plancheck"))
        if extra:
            base = base.replace(P.OUT_MARKER, extra + "\n" + P.OUT_MARKER, 1)
        size = P.PLANCHECK_SIZE.replace("{max}", str(MAX_PLAN_TASKS))
        if kind in fanout.FAN_OUT_KINDS and not ctx.get("part"):       # SPLIT_CHECK has no braces: it may go before .format
            size += "\n" + P.SPLIT_CHECK
        base = base.replace(P.OUT_MARKER, size + "\n" + P.PLANCHECK_REUSE + "\n" + P.OUT_MARKER, 1)
        return base.format(title=ctx["title"], fid=ctx["fid"], project=ctx["project"], desc=ctx["desc"],
                           spec=spec_ref(kind, lang, d), plan=d / ARTIFACT["plan"], out=d / PLAN_REVIEW) + P.BRIEF
    text = P.language_rule(ctx["note_lang"]) + P.COMMON.format(
        title=ctx["title"], fid=ctx["fid"], project=ctx["project"], desc=ctx["desc"],
        path=d / ARTIFACT[phase], qpath=d / QUESTIONS_FILE) + "\n\n"
    template = prompts_kinds.OVERRIDE.get((lang, kind, phase)) or (
        P.BUILD_RESUME if phase == "build" and (d / "work").exists() else P.STAGE_TEXT[phase])
    extra = prompts_kinds.EXTRA.get((lang, kind, phase))
    if extra:
        template += "\n" + extra
    doc = ctx.get("document") or {}                                  # a diagram's request; the other templates name none of it
    text += template.format(fid=ctx["fid"], spec=spec_ref(kind, lang, d), plan=d / ARTIFACT["plan"],
                            report=d / ARTIFACT["build"], work=d / "work", source=d / "source", command=ctx.get("command") or "",
                            doc_kind=doc.get("kind", ""), doc_subject=doc.get("subject") or prompts_kinds.DOC_NO_SUBJECT[lang],
                            doc_commit=doc.get("commit", ""), locale=prompts_kinds.DOC_LOCALE[lang])
    if phase in ("spec", "plan") and (d / ARTIFACT["concept"]).is_file():        # the user approved a solution concept: build on it
        text += P.CONCEPT_BLOCK.format(concept=d / ARTIFACT["concept"])
        review = d / CONCEPT_REVIEW
        found = open_findings(review.read_text(encoding="utf-8", errors="replace")) if review.is_file() else []
        if found:                                   # what the user accepted by approving: the next document must deal with it
            text += P.CONCEPT_RESERVATIONS.format(findings="\n".join(found))
    if phase == "build" and (d / PLAN_REVIEW).is_file() and not any(d.glob("review*.md")):   # until the code is reviewed, restarts included
        found = [x for x in open_findings((d / PLAN_REVIEW).read_text(encoding="utf-8", errors="replace")) if "**[LOW]" not in x]
        if found:
            text += P.PLAN_RESERVATIONS.format(findings="\n".join(found))
    if phase == "plan" and kind != "release":          # a release plan is a checklist, not a build to be sized
        text += P.PLAN_SIZE.replace("{max}", str(MAX_PLAN_TASKS))
        if kind in fanout.FAN_OUT_KINDS and not ctx.get("part"):       # JSON braces: appended after .format, like PLAN_SIZE
            text += P.SPLIT_FORMAT
    if ctx.get("base") and phase == "plan":          # a part that builds on earlier parts: where their code is
        text += P.BASE_PLAN.format(base=ctx["base"])
    if ctx.get("base") and phase == "build" and not (d / "work").exists():
        text += P.BASE_BUILD.format(base=ctx["base"], fid=ctx["fid"], work=d / "work")
    if phase == "review" and kind in ("feature", "fix", "maintenance", "analysis"):
        text += P.CRITIQUE_FIRST                        # the independent reviewers lead with the problems
    text += P.BRIEF
    if not ctx.get("has_vault", True):
        text += P.NO_VAULT_NOTE
    if ctx.get("feedback"):
        prev = d / f"{Path(ARTIFACT[phase]).stem}.v{ctx.get('rev', 0)}.md"
        text += P.CHANGES_BLOCK.format(feedback=ctx["feedback"], prev=prev, path=d / ARTIFACT[phase])
    return text
