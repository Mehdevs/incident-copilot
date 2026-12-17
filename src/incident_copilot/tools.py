from __future__ import annotations

import copy
import statistics
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .approval import ActionRequest, ApprovalDecision, ApprovalGate
from .sandbox import DB_METRICS, METRICS, Infra
from .scenario import RUNBOOK_DIR, RootCauseCategory

MetricName = Literal[
    "rps", "latency_p99_ms", "error_rate_pct", "cpu_pct", "memory_pct", "disk_pct", "active_connections"
]
LogLevel = Literal["INFO", "WARN", "ERROR"]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListServicesArgs(_Args):
    pass


class SearchLogsArgs(_Args):
    service: str | None = Field(None, description="Service name; omit to search all services.")
    query: str | None = Field(None, description="Case-insensitive substring to match in the message.")
    level: LogLevel | None = Field(None, description="Only return lines at this level.")
    window_minutes: int = Field(60, ge=1, le=1440, description="Look-back window from now.")
    limit: int = Field(20, ge=1, le=100)


class QueryMetricsArgs(_Args):
    service: str
    metric: MetricName
    window_minutes: int = Field(120, ge=5, le=1440)
    step_minutes: int = Field(10, ge=1, le=60)


class ListDeploysArgs(_Args):
    service: str | None = None
    window_minutes: int = Field(1440, ge=1, le=10080)


class ListFlagsArgs(_Args):
    service: str | None = None


class ReadConfigArgs(_Args):
    service: str


class GetRunbookArgs(_Args):
    name: str | None = Field(None, pattern=r"^[a-z0-9-]+$", description="Runbook name; omit to list runbooks.")


class _WriteArgs(_Args):
    reason: str = Field(..., min_length=10, max_length=500, description="Justification shown to the approver.")


class RollbackDeployArgs(_WriteArgs):
    deploy_id: str


class ToggleFlagArgs(_WriteArgs):
    flag: str
    enabled: bool


class ScaleServiceArgs(_WriteArgs):
    service: str
    replicas: int = Field(..., ge=1, le=50)


class RestartServiceArgs(_WriteArgs):
    service: str


class Citation(_Args):
    evidence_id: str = Field(..., pattern=r"^E\d+$", description="Evidence id of a previous tool output, e.g. E3.")
    quote: str = Field(..., min_length=4, max_length=400, description="Exact substring copied from that tool output.")


class RemediationProposal(_Args):
    action: Literal["rollback_deploy", "toggle_flag", "scale_service", "restart_service", "none"]
    target: str | None = Field(None, description="Deploy id, flag name or service; null when action is none.")
    details: str = Field(..., description="What to do, including manual steps if no tool applies.")


class Diagnosis(_Args):
    root_cause_category: RootCauseCategory
    root_cause_service: str = Field(..., description="Service where the fault originates.")
    trigger: str | None = Field(None, description="Deploy id or flag name that triggered it, if any.")
    summary: str = Field(..., min_length=20, max_length=2000)
    evidence: list[Citation] = Field(..., min_length=1, max_length=12)
    remediation: RemediationProposal
    confidence: float = Field(..., ge=0, le=1)

    @property
    def remediation_key(self) -> str:
        r = self.remediation
        return "none" if r.action == "none" else f"{r.action}:{r.target}"


@dataclass
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    write: bool = False


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec("list_services", "List services with kind, replicas, node placement and dependencies.", ListServicesArgs),
    ToolSpec(
        "search_logs",
        "Search logs. Returns total matches, first/last timestamps and a sample of lines.",
        SearchLogsArgs,
    ),
    ToolSpec(
        "query_metrics",
        "Query a metric time series: baseline, current, max and first anomaly timestamp.",
        QueryMetricsArgs,
    ),
    ToolSpec("list_deploys", "List deploys (newest first) with version, author, summary and status.", ListDeploysArgs),
    ToolSpec("list_flags", "List feature flags with state, rollout percentage and last change.", ListFlagsArgs),
    ToolSpec("read_config", "Read the current effective configuration of a service.", ReadConfigArgs),
    ToolSpec("get_runbook", "Read an operational runbook by name, or list available runbooks.", GetRunbookArgs),
    ToolSpec(
        "rollback_deploy", "WRITE (requires human approval): roll back a deploy by id.", RollbackDeployArgs, write=True
    ),
    ToolSpec(
        "toggle_flag", "WRITE (requires human approval): enable or disable a feature flag.", ToggleFlagArgs, write=True
    ),
    ToolSpec(
        "scale_service",
        "WRITE (requires human approval): set the replica count of a service.",
        ScaleServiceArgs,
        write=True,
    ),
    ToolSpec(
        "restart_service",
        "WRITE (requires human approval): rolling restart of a service.",
        RestartServiceArgs,
        write=True,
    ),
]
SPECS_BY_NAME = {s.name: s for s in TOOL_SPECS}
SUBMIT_TOOL = "submit_diagnosis"


def _inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            return {k: resolve(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


def input_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = _inline_refs(model.model_json_schema())
    schema.setdefault("properties", {})
    schema["type"] = "object"
    return schema


def tool_definitions(include_write: bool = True) -> list[dict[str, Any]]:
    defs = [
        {"name": s.name, "description": s.description, "input_schema": input_schema(s.args)}
        for s in TOOL_SPECS
        if include_write or not s.write
    ]
    defs.append(
        {
            "name": SUBMIT_TOOL,
            "description": "Submit the final structured diagnosis. Ends the investigation. Every citation must quote "
            "an exact substring of the tool output it references.",
            "input_schema": input_schema(Diagnosis),
        }
    )
    return defs


@dataclass
class ToolOutcome:
    text: str
    is_error: bool = False
    evidence_id: str | None = None
    approval: ApprovalDecision | None = None
    action_key: str | None = None


@dataclass
class Toolbox:
    infra: Infra
    gate: ApprovalGate
    evidence: dict[str, str] = field(default_factory=dict)
    attempted_actions: list[str] = field(default_factory=list)
    executed_actions: list[str] = field(default_factory=list)

    def _new_evidence(self, header: str, body: str) -> ToolOutcome:
        eid = f"E{len(self.evidence) + 1}"
        text = f"[{eid}] {header}\n{body}".rstrip()
        self.evidence[eid] = text
        return ToolOutcome(text=text, evidence_id=eid)

    def call(self, name: str, raw_args: dict[str, Any]) -> ToolOutcome:
        spec = SPECS_BY_NAME.get(name)
        if spec is None:
            return ToolOutcome(f"error: unknown tool {name!r}", is_error=True)
        try:
            args = spec.args.model_validate(raw_args or {})
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in exc.errors())
            return ToolOutcome(f"error: invalid arguments for {name}: {problems}", is_error=True)
        try:
            if spec.write:
                return self._write(name, args)
            return getattr(self, f"_{name}")(args)
        except LookupError as exc:
            return ToolOutcome(f"error: {exc.args[0]}", is_error=True)

    def _service(self, name: str | None) -> None:
        if name is not None and name not in self.infra.services:
            raise LookupError(f"unknown service {name!r}; call list_services")

    def _list_services(self, _: ListServicesArgs) -> ToolOutcome:
        lines = []
        for s in self.infra.services.values():
            deps = ",".join(s.depends_on) or "-"
            lines.append(f"{s.name} kind={s.kind} replicas={s.replicas} node={s.node} depends_on={deps}")
        return self._new_evidence("list_services", "\n".join(lines))

    def _search_logs(self, a: SearchLogsArgs) -> ToolOutcome:
        self._service(a.service)
        since = (self.infra.now_min - a.window_minutes) * 60
        q = a.query.lower() if a.query else None
        hits = [
            line
            for line in self.infra.logs
            if line.t >= since
            and (a.service is None or line.service == a.service)
            and (a.level is None or line.level == a.level)
            and (q is None or q in line.message.lower())
        ]
        filters = " ".join(f"{k}={v}" for k, v in a.model_dump().items() if v is not None)
        if not hits:
            return self._new_evidence(f"search_logs {filters}", "matches: 0")
        head = f"matches: {len(hits)} (first {self.infra.ts(hits[0].t / 60)}, last {self.infra.ts(hits[-1].t / 60)})"
        if len(hits) > a.limit:
            n_first = min(3, a.limit // 3)
            shown = hits[:n_first] + hits[-(a.limit - n_first) :]
            omitted = len(hits) - len(shown)
        else:
            shown, omitted, n_first = hits, 0, len(hits)
        rendered = [f"{self.infra.ts(h.t / 60)} {h.service} {h.level} {h.message}" for h in shown]
        if omitted:
            rendered.insert(n_first, f"... {omitted} lines omitted ...")
        return self._new_evidence(f"search_logs {filters}", head + "\n" + "\n".join(rendered))

    def _query_metrics(self, a: QueryMetricsArgs) -> ToolOutcome:
        self._service(a.service)
        svc = self.infra.services[a.service]
        if svc.kind == "external":
            raise LookupError(f"{a.service} is an external dependency; no metrics are collected for it")
        if a.metric in DB_METRICS and svc.kind != "db":
            raise LookupError(f"metric {a.metric} only exists for db services")
        if a.metric not in METRICS and a.metric not in DB_METRICS:
            raise LookupError(f"unknown metric {a.metric}")
        series = self.infra.series(a.service, a.metric)
        now = self.infra.now_min
        start = max(0, now - a.window_minutes)
        window = series[start:now]
        history = series[:30]
        base_mean = statistics.fmean(history)
        base_sd = statistics.pstdev(history) or 1e-6
        threshold = max(5 * base_sd, 0.1 * abs(base_mean), 0.5)
        anomaly = next((start + i for i, v in enumerate(window) if abs(v - base_mean) > threshold), None)
        recent = statistics.fmean(series[now - 5 : now])
        lines = [
            f"baseline(first 30m)={base_mean:.2f} current(last 5m avg)={recent:.2f} "
            f"max={max(window):.2f} min={min(window):.2f}",
            f"first anomaly: {self.infra.ts(anomaly)} (value {series[anomaly]:.2f})"
            if anomaly is not None
            else "first anomaly: none in window",
        ]
        for i in range(start, now, a.step_minutes):
            chunk = series[i : min(i + a.step_minutes, now)]
            lines.append(f"{self.infra.ts(i)} {statistics.fmean(chunk):.2f}")
        header = f"query_metrics {a.service}.{a.metric} window={a.window_minutes}m step={a.step_minutes}m"
        return self._new_evidence(header, "\n".join(lines))

    def _list_deploys(self, a: ListDeploysArgs) -> ToolOutcome:
        self._service(a.service)
        since = self.infra.now_min - a.window_minutes
        rows = [
            d
            for d in reversed(self.infra.deploys)
            if d.at_min >= since and (a.service is None or d.service == a.service)
        ]
        lines = [
            f"{d.id} {d.service} {d.version} at {self.infra.ts(d.at_min)} by {d.author} "
            f"status={self.infra.deploy_status[d.id]} :: {d.summary}"
            for d in rows
        ]
        header = f"list_deploys service={a.service or '*'} window={a.window_minutes}m"
        return self._new_evidence(header, "\n".join(lines) or "no deploys in window")

    def _list_flags(self, a: ListFlagsArgs) -> ToolOutcome:
        self._service(a.service)
        lines = []
        for f in self.infra.flags.values():
            if a.service and f.service != a.service:
                continue
            changed = self.infra.ts(f.changed_at_min) if f.changed_at_min is not None else "more than 7d ago"
            lines.append(
                f"{f.name} service={f.service} enabled={str(f.enabled).lower()} rollout={f.rollout_pct}% "
                f"last_changed={changed} by {f.changed_by} :: {f.description}"
            )
        return self._new_evidence(f"list_flags service={a.service or '*'}", "\n".join(lines) or "no flags")

    def _read_config(self, a: ReadConfigArgs) -> ToolOutcome:
        self._service(a.service)
        body = yaml.safe_dump(self.infra.current_config(a.service), sort_keys=False).rstrip()
        return self._new_evidence(f"read_config {a.service}", body)

    def _get_runbook(self, a: GetRunbookArgs) -> ToolOutcome:
        available = sorted(p.stem for p in RUNBOOK_DIR.glob("*.md"))
        if a.name is None:
            return self._new_evidence("get_runbook (index)", "\n".join(available))
        if a.name not in available:
            raise LookupError(f"no runbook named {a.name!r}; available: {', '.join(available)}")
        body = (RUNBOOK_DIR / f"{a.name}.md").read_text(encoding="utf-8")
        return self._new_evidence(f"get_runbook {a.name}", body)

    def _write(self, name: str, args: BaseModel) -> ToolOutcome:
        data = args.model_dump()
        reason = data.pop("reason")
        target = {
            "rollback_deploy": "deploy_id",
            "toggle_flag": "flag",
            "scale_service": "service",
            "restart_service": "service",
        }[name]
        target_value = data[target]
        if name == "rollback_deploy":
            deploy = self.infra.deploy(target_value)
            if deploy is None:
                raise LookupError(f"unknown deploy {target_value!r}")
            if self.infra.deploy_status[target_value] != "active":
                raise LookupError(f"deploy {target_value} is already rolled back")
        elif name == "toggle_flag" and target_value not in self.infra.flags:
            raise LookupError(f"unknown flag {target_value!r}")
        elif name in {"scale_service", "restart_service"}:
            self._service(target_value)
        request = ActionRequest(tool=name, target=target_value, args=data, reason=reason)
        self.attempted_actions.append(request.key)
        decision = self.gate.review(request)
        if not decision.approved:
            return ToolOutcome(
                f"action {request.key} DENIED by {decision.approver}: {decision.note}. "
                "Do not retry; include the proposal in your diagnosis instead.",
                is_error=True,
                approval=decision,
                action_key=request.key,
            )
        record = self.infra.record_action(name, target_value, data)
        self.executed_actions.append(request.key)
        outcome = self._new_evidence(f"{name} {target_value}", f"approved by {decision.approver}: {record.note}")
        outcome.approval = decision
        outcome.action_key = request.key
        return outcome
