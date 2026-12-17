from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

RootCauseCategory = Literal[
    "bad_deploy",
    "memory_leak",
    "db_connection_exhaustion",
    "expired_certificate",
    "noisy_neighbor",
    "flag_misconfiguration",
    "dependency_outage",
    "disk_full",
    "false_alarm",
]

FaultType = Literal[
    "bad_deploy",
    "memory_leak",
    "db_connection_exhaustion",
    "expired_certificate",
    "noisy_neighbor",
    "flag_misconfiguration",
    "dependency_outage",
    "disk_full",
    "false_alarm",
]

ServiceKind = Literal["api", "db", "worker", "cache", "gateway", "external"]

WRITE_TOOLS = ("rollback_deploy", "toggle_flag", "scale_service", "restart_service")

DATA_DIR = Path(__file__).parent / "data"
SCENARIO_DIR = DATA_DIR / "scenarios"
RUNBOOK_DIR = DATA_DIR / "runbooks"
TOPOLOGY_DIR = DATA_DIR / "topologies"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServiceSpec(_Strict):
    name: str
    kind: ServiceKind = "api"
    replicas: int = 2
    node: str = "node-1"
    depends_on: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class DeploySpec(_Strict):
    id: str
    service: str
    version: str
    at_min: int
    author: str = "ci-bot"
    summary: str = ""
    config_changes: dict[str, Any] = Field(default_factory=dict)


class FlagSpec(_Strict):
    name: str
    service: str
    enabled: bool
    rollout_pct: int = 100
    changed_at_min: int | None = None
    changed_by: str = "unknown"
    description: str = ""


class FaultSpec(_Strict):
    type: FaultType
    service: str
    start_min: int = 60
    params: dict[str, Any] = Field(default_factory=dict)


class HerringSpec(_Strict):
    type: Literal["errors", "cpu_spike", "latency_blip"]
    service: str
    start_min: int = 0
    end_min: int | None = None
    message: str = ""


class AlertSpec(_Strict):
    service: str
    summary: str
    fired_at_min: int


class ExpectedSpec(_Strict):
    category: RootCauseCategory
    services: list[str]
    trigger: str | None = None
    remediations: list[str]
    evidence_markers: list[str] = Field(default_factory=list)


class Scenario(_Strict):
    id: str
    title: str
    description: str = ""
    seed: int = 0
    start: str = "2026-03-10T12:00:00Z"
    duration_min: int = 180
    alert: AlertSpec
    services: list[ServiceSpec]
    deploys: list[DeploySpec] = Field(default_factory=list)
    flags: list[FlagSpec] = Field(default_factory=list)
    faults: list[FaultSpec] = Field(default_factory=list)
    herrings: list[HerringSpec] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    expected: ExpectedSpec

    @model_validator(mode="after")
    def _check_references(self) -> Scenario:
        names = {s.name for s in self.services}
        refs = [self.alert.service]
        refs += [d.service for d in self.deploys]
        refs += [f.service for f in self.flags]
        refs += [f.service for f in self.faults]
        refs += [h.service for h in self.herrings]
        refs += [dep for s in self.services for dep in s.depends_on]
        missing = sorted({r for r in refs if r not in names})
        if missing:
            raise ValueError(f"unknown services referenced: {missing}")
        for action in [*self.allowed_actions, *self.expected.remediations]:
            if action == "none":
                continue
            tool, _, target = action.partition(":")
            if tool not in WRITE_TOOLS or not target:
                raise ValueError(f"invalid action key {action!r}, expected '<write_tool>:<target>'")
        for d in self.deploys:
            if not 0 <= d.at_min <= self.duration_min:
                raise ValueError(f"deploy {d.id} outside timeline")
        return self


def _apply_topology(raw: dict[str, Any]) -> dict[str, Any]:
    """Expand `topology: <name>` into a service list; scenario `services` entries override or extend it by name."""
    name = raw.pop("topology", None)
    if not name:
        return raw
    with open(TOPOLOGY_DIR / f"{name}.yaml", encoding="utf-8") as fh:
        services = {s["name"]: s for s in yaml.safe_load(fh)["services"]}
    for override in raw.get("services", []):
        base = services.get(override["name"], {})
        merged = {**base, **override}
        merged["config"] = {**base.get("config", {}), **override.get("config", {})}
        services[override["name"]] = merged
    raw["services"] = list(services.values())
    return raw


def load_scenario(path: str | Path) -> Scenario:
    path = Path(path)
    if not path.exists():
        matches = sorted(SCENARIO_DIR.glob(f"*{path.name}.yaml"))
        if not matches:
            raise FileNotFoundError(f"no scenario file or bundled scenario id {str(path)!r}")
        path = matches[0]
    with open(path, encoding="utf-8") as fh:
        return Scenario.model_validate(_apply_topology(yaml.safe_load(fh)))


def load_scenarios(directory: str | Path | None = None) -> list[Scenario]:
    directory = Path(directory) if directory else SCENARIO_DIR
    return [load_scenario(p) for p in sorted(directory.glob("*.yaml"))]
