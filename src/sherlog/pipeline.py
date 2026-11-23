"""Orchestrates: collect -> triage -> investigate -> fix/comment -> notify -> record."""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, ContextManager

from .agent.loop import run_agent
from .agent.tools.registry import ToolEnv
from .chat import build_transcript
from .config import Config
from .context import collect_context, signature
from .flaky import apply_flaky_evidence
from .fix.guards import GuardError, should_open_pr
from .fix.patcher import apply_edits
from .fix.pr import open_fix_pr, render_body
from .fix.verify import Verification, verify_patch
from .llm.base import LLMClient
from .models import Diagnosis, Outcome, RunInfo
from .notifiers.base import Notifier
from .providers.base import CIProvider
from .redact import Redactor
from .sandbox.base import Sandbox, SandboxUnavailable
from .store.db import Record, Store
from .summary import summarize
from .triage import triage

log = logging.getLogger("sherlog")


@dataclass
class Result:
    run: RunInfo
    diagnosis: Diagnosis
    outcome: Outcome
    url: str = ""
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)
    id: int = 0  # investigation id in the store (0 for dry runs)


@dataclass
class Deps:
    cfg: Config
    provider: CIProvider
    llm: LLMClient
    store: Store
    redactor: Redactor
    notifiers: list[Notifier] = field(default_factory=list)
    # (clone_url, sha) -> context manager yielding checkout path
    checkout: Callable[[str, str], ContextManager[Path]] | None = None
    sandbox_factory: Callable[[Path], Sandbox] | None = None


def investigate(deps: Deps, run: str, dry_run: bool = False) -> Result:
    cfg, prov = deps.cfg, deps.provider
    t0 = time.monotonic()
    ref = prov.parse_run(run)
    ctx = collect_context(prov, ref, cfg)
    # Redact once at the boundary; everything downstream (agent, PR body, Slack) sees clean text.
    ctx.log, ctx.diff, ctx.workflow_yaml = (deps.redactor.redact(x) for x in (ctx.log, ctx.diff, ctx.workflow_yaml))
    tri = triage(ctx)
    notes: list[str] = []
    ctx.signature = signature(ctx.log)
    ctx.similar = deps.store.similar(ref.repo, ctx.signature, cfg.similar, exclude_run_id=ref.run_id)
    if ctx.similar:
        notes.append(f"{len(ctx.similar)} similar past failure(s) given to the agent as hints "
                     f"(best: run {ctx.similar[0].run_id}, similarity {ctx.similar[0].similarity})")

    co = deps.checkout(prov.clone_url(ref.repo), ctx.run.sha) if deps.checkout else _nullcontext(None)
    with co as repo_dir:
        sandbox = None
        if repo_dir and deps.sandbox_factory:
            try:
                sandbox = deps.sandbox_factory(repo_dir)
            except SandboxUnavailable as e:
                notes.append(f"sandbox disabled: {e}")
        env = ToolEnv(ctx=ctx, repo_dir=repo_dir, redactor=deps.redactor, sandbox=sandbox,
                      max_bytes=cfg.agent.max_tool_output_bytes, flaky_max_runs=cfg.agent.flaky_max_runs,
                      flaky_budget_seconds=cfg.agent.flaky_budget_seconds)
        res = run_agent(deps.llm, ctx, tri, env, cfg.agent, deps.redactor)
        d = apply_flaky_evidence(res.diagnosis, env.flaky_measurements)
        seconds = time.monotonic() - t0

        outcome, url = Outcome.NONE, ""
        extra_in = extra_out = 0
        ok, why = should_open_pr(d, cfg.fix)
        verification: Verification | None = None
        if ok and repo_dir is not None:
            try:
                files = apply_edits(repo_dir, d.fix_proposal, cfg.fix)  # type: ignore[arg-type]
            except GuardError as e:
                ok, why = False, f"patch rejected: {e}"
            else:
                if cfg.fix.verify:
                    verification = verify_patch(d.fix_proposal.verify_command, repo_dir, files,  # type: ignore[union-attr]
                                                deps.sandbox_factory, cfg, deps.redactor)
                    if not verification.ok:
                        ok, why = False, f"patch not verified ({verification.status}): {verification.reason}"
        planned = Outcome.PR if (ok and repo_dir is not None) else Outcome.COMMENT
        if cfg.summary.enabled:
            sm = summarize(deps.llm, ctx.run, d, planned, cfg.summary, deps.redactor)
            d.summary, extra_in, extra_out = sm.text, sm.input_tokens, sm.output_tokens
        if dry_run:
            notes.append(f"dry run: would {'open PR' if ok else 'comment'} ({why})")
        else:
            if ok and repo_dir is not None:
                try:
                    url = open_fix_pr(prov, ctx, d, repo_dir, cfg.fix, deps.redactor, verification)
                    outcome = Outcome.PR
                except (GuardError, ValueError) as e:
                    notes.append(f"fix rejected ({e}); falling back to comment")
            else:
                notes.append(f"no PR: {why}")
            if outcome is not Outcome.PR:
                body = deps.redactor.redact(render_body(ctx, d, pr=False, v=verification))
                url = prov.post_comment(ref.repo, ctx.run, body)
                outcome = Outcome.COMMENT
            if cfg.summary.enabled and outcome != planned:  # the PR fell through: the note must match what happened
                sm = summarize(deps.llm, ctx.run, d, outcome, cfg.summary, deps.redactor)
                d.summary, extra_in, extra_out = sm.text, extra_in + sm.input_tokens, extra_out + sm.output_tokens

    for n in deps.notifiers:
        try:
            n.notify(ctx.run, d, outcome, url)
        except Exception as e:  # notifier failure must never lose the result
            notes.append(f"notifier {n.name} failed: {e}")

    inv_id = 0
    if not dry_run:
        inv_id = deps.store.add(Record(
            provider=ref.provider, repo=ref.repo, run_id=ref.run_id, job=ctx.run.job,
            failure_type=d.failure_type.value, flaky_score=ctx.flaky_score, confidence=d.confidence,
            risk=d.risk.value, outcome=outcome.value, fixed=outcome is Outcome.PR, pr_url=url if outcome is Outcome.PR else "",
            seconds_to_diagnose=round(seconds, 2), steps=res.steps, input_tokens=res.input_tokens + extra_in,
            output_tokens=res.output_tokens + extra_out, summary=d.summary, model=deps.llm.model,
            root_cause=deps.redactor.redact(d.root_cause)[:500], signature=ctx.signature,
            fix_json=_fix_json(d, deps.redactor), flaky_rate=d.flaky.rate if d.flaky else None,
            verification=verification.status if verification else "",
            transcript=build_transcript(res.transcript, deps.redactor, cfg.chat),
            diagnosis_json=_diagnosis_json(d, env, tri, deps.redactor)))
    return Result(ctx.run, d, outcome, url, seconds, notes, inv_id)


@contextmanager
def _nullcontext(v):
    yield v


def _fix_json(d: Diagnosis, redactor: Redactor, max_chars: int = 800) -> str:
    """Compact, redacted copy of the proposed fix for reuse as a hint later."""
    fp = d.fix_proposal
    if fp is None or not fp.edits:
        return ""
    return redactor.redact(json.dumps({
        "summary": fp.summary[:500],
        "edits": [{"path": e.path, "old": e.old[:max_chars], "new": e.new[:max_chars]} for e in fp.edits[:3]]}))


def _diagnosis_json(d: Diagnosis, env: ToolEnv, tri, redactor: Redactor) -> str:
    """Everything structured that sherlog concluded, for follow-up questions and the dashboard."""
    return redactor.redact(json.dumps({
        "diagnosis": d.model_dump(mode="json", exclude={"fix_proposal"}),
        "hypotheses": [h.model_dump() for h in env.hypotheses],
        "heuristic_triage": tri.model_dump(mode="json")}))
