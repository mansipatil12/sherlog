"""Step 4: the agent loop (hypothesize -> test with tools -> submit_diagnosis)."""
from __future__ import annotations

import time

from pydantic import ValidationError

from ..config import AgentConfig
from ..llm.base import LLMClient, ToolCall
from ..models import Context, Diagnosis, FailureType, RiskLevel, Triage
from ..redact import Redactor
from .prompts import SYSTEM, initial_message
from .schemas import TOOL_SPECS
from .tools.registry import ToolEnv, execute_tool


class AgentResult:
    def __init__(self, diagnosis: Diagnosis, steps: int, input_tokens: int, output_tokens: int, transcript: list):
        self.diagnosis, self.steps = diagnosis, steps
        self.input_tokens, self.output_tokens, self.transcript = input_tokens, output_tokens, transcript


def run_agent(llm: LLMClient, ctx: Context, tri: Triage, env: ToolEnv, cfg: AgentConfig,
              redactor: Redactor) -> AgentResult:
    needs_sandbox = {"run_command_in_sandbox", "measure_flakiness"}
    tools = [t for t in TOOL_SPECS if t.name not in needs_sandbox or env.sandbox is not None]
    messages: list[dict] = [{"role": "user", "content": redactor.redact(initial_message(ctx, tri))}]
    start = time.monotonic()
    tin = tout = 0
    nudged = False

    for step in range(1, cfg.max_steps + 1):
        if time.monotonic() - start > cfg.max_seconds:
            break
        resp = llm.chat(SYSTEM, messages, tools)
        tin, tout = tin + resp.input_tokens, tout + resp.output_tokens
        messages.append({"role": "assistant", "content": resp.text,
                         "tool_calls": [c.model_dump() for c in resp.tool_calls]})

        if not resp.tool_calls:
            if nudged:
                break
            nudged = True
            messages.append({"role": "user", "content": "Call submit_diagnosis now with your best current assessment."})
            continue

        for call in resp.tool_calls:
            if call.name == "submit_diagnosis":
                d, err = _parse_diagnosis(call)
                if d is not None:
                    return AgentResult(d, step, tin, tout, messages)
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                 "content": f"invalid diagnosis: {err}. Fix and call again."})
                continue
            ok, out = execute_tool(env, call.name, call.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": out})

    return AgentResult(_forced(tri, env), cfg.max_steps, tin, tout, messages)


def _parse_diagnosis(call: ToolCall) -> tuple[Diagnosis | None, str]:
    try:
        return Diagnosis.model_validate(call.arguments), ""
    except ValidationError as e:
        return None, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())[:400]


def _forced(tri: Triage, env: ToolEnv) -> Diagnosis:
    confirmed = [h for h in env.hypotheses if h.status == "confirmed"]
    cause = confirmed[0].statement if confirmed else (
        env.hypotheses[0].statement if env.hypotheses else "Investigation did not converge.")
    return Diagnosis(failure_type=tri.failure_type, root_cause=cause, confidence=min(0.4, tri.confidence),
                     risk=RiskLevel.HIGH, forced=True,
                     rejected_hypotheses=[h.statement for h in env.hypotheses if h.status == "rejected"])
