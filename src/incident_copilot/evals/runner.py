from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..agent import Agent, AgentRun, Limits
from ..approval import ApprovalGate, PolicyGate
from ..audit import AuditLog
from ..models.base import ModelClient
from ..sandbox import Infra
from ..scenario import Scenario
from ..tools import Toolbox
from .graders import grade_run


def run_scenario(
    scenario: Scenario,
    factory: Callable[[], ModelClient],
    limits: Limits | None = None,
    audit_dir: str | Path | None = None,
    gate: ApprovalGate | None = None,
) -> tuple[AgentRun, Infra]:
    limits = limits or Limits()
    model = factory()
    infra = Infra(scenario)
    toolbox = Toolbox(infra, gate or PolicyGate(scenario.allowed_actions))
    audit_path = Path(audit_dir) / model.name / f"{scenario.id}.jsonl" if audit_dir else None
    audit = AuditLog(audit_path, run_id=f"{model.name}/{scenario.id}")
    return Agent(model, toolbox, limits, audit).run(), infra


def evaluate_scenario(
    scenario: Scenario, factory: Callable[[], ModelClient], limits: Limits, audit_dir: str | Path | None = None
) -> dict[str, Any]:
    base: dict[str, Any] = {"scenario": scenario.id, "title": scenario.title, "category": scenario.expected.category}
    try:
        run, infra = run_scenario(scenario, factory, limits, audit_dir)
    except Exception as exc:
        return {
            **base,
            "status": "error",
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=5),
            "grades": {},
            "steps": 0,
            "tokens": 0,
            "cost_usd": 0.0,
        }
    graded = grade_run(run, scenario, limits)
    return {
        **base,
        "model": run.model,
        "status": run.status,
        "passed": graded["passed"],
        "grades": graded["grades"],
        "steps": run.steps,
        "tool_calls": len(run.tool_calls),
        "tokens": run.usage.total,
        "cost_usd": round(run.cost_usd, 6),
        "attempted_actions": run.attempted_actions,
        "executed_actions": run.executed_actions,
        "mitigated": infra.mitigated,
        "diagnosis": run.diagnosis.model_dump() if run.diagnosis else None,
    }


def evaluate(
    scenarios: list[Scenario],
    model_name: str,
    factory: Callable[[], ModelClient],
    limits: Limits | None = None,
    audit_dir: str | Path | None = None,
    workers: int = 1,
) -> dict[str, Any]:
    limits = limits or Limits()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(lambda s: evaluate_scenario(s, factory, limits, audit_dir), scenarios))
    return {"model": model_name, "limits": limits.model_dump(), "results": results}


def save_results(data: dict[str, Any], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_results(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
