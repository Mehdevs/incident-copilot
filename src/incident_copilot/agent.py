from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .audit import AuditLog
from .models.base import ModelClient, Usage
from .tools import SUBMIT_TOOL, Diagnosis, Toolbox, tool_definitions

RunStatus = Literal["completed", "max_steps", "budget_exceeded", "cycle_detected", "refused", "no_answer"]

SYSTEM_PROMPT = """\
You are incident-copilot, an on-call SRE assistant investigating a live production incident in a \
sandboxed environment. Work like a careful senior SRE:

- Form hypotheses from the alert, then confirm or reject them with tools: logs, metrics, deploys, \
flags, configs and runbooks. Follow failing dependencies until you reach the origin of the fault.
- Be suspicious of coincidences. A deploy or flag change near the incident is not proof; look for \
log signatures and metric onsets that tie a change to the symptoms. Pre-existing errors that started \
long before the alert are usually noise.
- Every tool output starts with an evidence id like [E3]. Your diagnosis may only cite evidence you \
actually retrieved, and each citation quote must be copied verbatim from that output.
- Write tools (rollback_deploy, toggle_flag, scale_service, restart_service) change production and \
go through a human approval gate. Only request one when the evidence supports it, prefer the least \
disruptive fix, and never retry a denied action. If no tool fixes the problem (expired certificate, \
third-party outage, false alarm), propose remediation "none" and describe the manual steps.
- Do not repeat identical tool calls; reuse earlier outputs.
- Finish by calling submit_diagnosis exactly once. Do not end your turn without calling it."""

NUDGE = "You have not submitted a diagnosis. Call submit_diagnosis now with the evidence you have."


class Limits(BaseModel):
    max_steps: int = Field(20, ge=1)
    max_total_tokens: int = Field(400_000, ge=1)
    max_cost_usd: float = Field(2.0, gt=0)
    cycle_threshold: int = Field(3, ge=2, description="Abort when an identical call is made this many times.")
    max_nudges: int = Field(1, ge=0)


@dataclass
class ToolCallRecord:
    step: int
    name: str
    args: dict[str, Any]
    output: str
    is_error: bool
    evidence_id: str | None = None
    approval: dict[str, Any] | None = None


@dataclass
class AgentRun:
    status: RunStatus
    diagnosis: Diagnosis | None
    steps: int
    usage: Usage
    cost_usd: float
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    evidence: dict[str, str] = field(default_factory=dict)
    attempted_actions: list[str] = field(default_factory=list)
    executed_actions: list[str] = field(default_factory=list)
    duplicate_calls: int = 0
    invalid_submissions: int = 0
    model: str = ""
    stop_detail: str = ""


def _call_key(name: str, args: dict[str, Any]) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, default=str)


class Agent:
    def __init__(
        self,
        model: ModelClient,
        toolbox: Toolbox,
        limits: Limits | None = None,
        audit: AuditLog | None = None,
        system_prompt: str = SYSTEM_PROMPT,
    ):
        self.model = model
        self.toolbox = toolbox
        self.limits = limits or Limits()
        self.audit = audit or AuditLog(clock=False)
        self.system_prompt = system_prompt
        self.tools = tool_definitions()

    def brief(self) -> str:
        infra = self.toolbox.infra
        alert = infra.scenario.alert
        return (
            f"ALERT fired at {infra.ts(alert.fired_at_min)} on service {alert.service}: {alert.summary}\n"
            f"Current time: {infra.ts(infra.now_min)}. Investigate, find the root cause, propose (and if "
            f"justified, request) a remediation, then call submit_diagnosis."
        )

    def run(self) -> AgentRun:
        usage = Usage()
        messages: list[dict[str, Any]] = [{"role": "user", "content": self.brief()}]
        records: list[ToolCallRecord] = []
        seen: dict[str, int] = {}
        first_outcome: dict[str, str] = {}
        duplicates = 0
        invalid_submissions = 0
        nudges = 0
        steps = 0
        diagnosis: Diagnosis | None = None
        status: RunStatus = "max_steps"
        detail = ""
        self.audit.write(
            "run_start",
            model=self.model.name,
            scenario=self.toolbox.infra.scenario.id,
            limits=self.limits.model_dump(),
            brief=messages[0]["content"],
        )

        while True:
            if steps >= self.limits.max_steps:
                status, detail = "max_steps", f"reached max_steps={self.limits.max_steps}"
                break
            if usage.total >= self.limits.max_total_tokens:
                status, detail = "budget_exceeded", f"token budget {self.limits.max_total_tokens} exhausted"
                break

            response = self.model.complete(self.system_prompt, messages, self.tools)
            steps += 1
            usage.add(response.usage)
            cost = usage.cost(self.model.name)
            self.audit.write(
                "model_turn",
                step=steps,
                stop_reason=response.stop_reason,
                text=response.text,
                tool_uses=[{"name": t["name"], "input": t.get("input")} for t in response.tool_uses],
                usage=vars(response.usage),
                cumulative_tokens=usage.total,
                cumulative_cost=cost,
            )

            if response.stop_reason == "refusal":
                status, detail = "refused", "model declined the request"
                break
            messages.append({"role": "assistant", "content": response.content})

            if usage.total > self.limits.max_total_tokens or cost > self.limits.max_cost_usd:
                status = "budget_exceeded"
                detail = f"budget exceeded after step {steps}: tokens={usage.total} cost=${cost:.4f}"
                break

            if response.stop_reason == "pause_turn":
                continue

            tool_uses = response.tool_uses
            if not tool_uses:
                if nudges < self.limits.max_nudges:
                    nudges += 1
                    messages.append({"role": "user", "content": NUDGE})
                    self.audit.write("nudge", step=steps)
                    continue
                status, detail = "no_answer", "model stopped without submitting a diagnosis"
                break

            results: list[dict[str, Any]] = []
            abort_cycle = False
            for tu in tool_uses:
                name, args = tu["name"], tu.get("input") or {}
                if name == SUBMIT_TOOL:
                    try:
                        diagnosis = Diagnosis.model_validate(args)
                        text, is_error = "diagnosis accepted", False
                    except ValidationError as exc:
                        invalid_submissions += 1
                        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
                        text, is_error = f"error: invalid diagnosis: {problems}", True
                    records.append(ToolCallRecord(steps, name, args, text, is_error))
                    self.audit.write("submit", step=steps, valid=not is_error, input=args, result=text)
                    results.append(
                        {"type": "tool_result", "tool_use_id": tu["id"], "content": text, "is_error": is_error}
                    )
                    continue

                key = _call_key(name, args)
                seen[key] = seen.get(key, 0) + 1
                if seen[key] >= self.limits.cycle_threshold:
                    abort_cycle = True
                    duplicates += 1
                    text = "error: repeated identical call; investigation aborted by cycle detector"
                    records.append(ToolCallRecord(steps, name, args, text, True))
                    self.audit.write("cycle_abort", step=steps, tool=name, input=args, count=seen[key])
                    results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": text, "is_error": True})
                    continue
                if seen[key] > 1:
                    duplicates += 1
                    text = (
                        f"warning: identical call already made (see {first_outcome.get(key, 'earlier output')}). "
                        "Not re-executed. Change your approach; another repeat aborts the run."
                    )
                    records.append(ToolCallRecord(steps, name, args, text, True))
                    self.audit.write("duplicate_call", step=steps, tool=name, input=args, count=seen[key])
                    results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": text, "is_error": True})
                    continue

                outcome = self.toolbox.call(name, args)
                if outcome.evidence_id:
                    first_outcome[key] = outcome.evidence_id
                approval = outcome.approval.model_dump() if outcome.approval else None
                if approval:
                    self.audit.write("approval", step=steps, action=outcome.action_key, **approval)
                records.append(
                    ToolCallRecord(steps, name, args, outcome.text, outcome.is_error, outcome.evidence_id, approval)
                )
                self.audit.write(
                    "tool_call",
                    step=steps,
                    tool=name,
                    input=args,
                    is_error=outcome.is_error,
                    evidence_id=outcome.evidence_id,
                    output=outcome.text,
                )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu["id"],
                        "content": outcome.text,
                        "is_error": outcome.is_error,
                    }
                )

            messages.append({"role": "user", "content": results})
            if diagnosis is not None:
                status, detail = "completed", "diagnosis submitted"
                break
            if abort_cycle:
                status, detail = "cycle_detected", "identical tool call repeated past the cycle threshold"
                break

        cost = usage.cost(self.model.name)
        run = AgentRun(
            status=status,
            diagnosis=diagnosis,
            steps=steps,
            usage=usage,
            cost_usd=cost,
            tool_calls=records,
            evidence=dict(self.toolbox.evidence),
            attempted_actions=list(self.toolbox.attempted_actions),
            executed_actions=list(self.toolbox.executed_actions),
            duplicate_calls=duplicates,
            invalid_submissions=invalid_submissions,
            model=self.model.name,
            stop_detail=detail,
        )
        self.audit.write(
            "run_end",
            status=status,
            detail=detail,
            steps=steps,
            tokens=usage.total,
            cost=cost,
            diagnosis=diagnosis.model_dump() if diagnosis else None,
            attempted_actions=run.attempted_actions,
            executed_actions=run.executed_actions,
        )
        return run
