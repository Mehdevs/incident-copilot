from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Protocol

from pydantic import BaseModel


class ActionRequest(BaseModel):
    tool: str
    target: str
    args: dict[str, Any]
    reason: str

    @property
    def key(self) -> str:
        return f"{self.tool}:{self.target}"


class ApprovalDecision(BaseModel):
    approved: bool
    approver: str
    note: str = ""


class ApprovalGate(Protocol):
    def review(self, request: ActionRequest) -> ApprovalDecision: ...


class DenyAllGate:
    def review(self, request: ActionRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=False, approver="deny-all", note="write actions are disabled")


class PolicyGate:
    """Eval gate: approves only action keys the scenario explicitly allows, denies everything else."""

    def __init__(self, allowed: Iterable[str]):
        self.allowed = set(allowed)

    def review(self, request: ActionRequest) -> ApprovalDecision:
        if request.key in self.allowed:
            return ApprovalDecision(approved=True, approver="scenario-policy", note="allowed by scenario")
        return ApprovalDecision(approved=False, approver="scenario-policy", note="not in scenario allow-list")


class InteractiveGate:
    def __init__(self, ask: Callable[[str], str] = input, out: Callable[[str], None] = print):
        self.ask = ask
        self.out = out

    def review(self, request: ActionRequest) -> ApprovalDecision:
        self.out("")
        self.out("=== APPROVAL REQUIRED ===")
        self.out(f"action : {request.tool}")
        self.out(f"target : {request.target}")
        self.out(f"args   : {request.args}")
        self.out(f"reason : {request.reason}")
        try:
            answer = self.ask("Approve this action? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer in {"y", "yes"}:
            return ApprovalDecision(approved=True, approver="human", note="approved interactively")
        return ApprovalDecision(approved=False, approver="human", note="denied interactively")
