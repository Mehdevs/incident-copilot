from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .offline import OfflinePolicyModel, Policy

EID = re.compile(r"^\[(E\d+)\]")


@dataclass
class Output:
    text: str

    @property
    def eid(self) -> str | None:
        m = EID.match(self.text)
        return m.group(1) if m else None

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()[1:]

    def find(self, needle: str) -> str | None:
        return next((ln for ln in self.lines if needle.lower() in ln.lower()), None)

    @property
    def matches(self) -> int:
        m = re.search(r"matches: (\d+)", self.text)
        return int(m.group(1)) if m else 0


@dataclass
class Case:
    category: str
    service: str
    trigger: str | None = None
    action: str = "none"
    target: str | None = None
    action_args: dict[str, Any] = field(default_factory=dict)
    details: str = ""
    summary: str = ""
    confidence: float = 0.8
    runbook: str = "alert-triage"


SIGNATURES: list[tuple[str, str]] = [
    ("x509", "expired_certificate"),
    ("too many clients", "db_connection_exhaustion"),
    ("acquiring connection from pool", "db_connection_exhaustion"),
    ("service unavailable", "dependency_outage"),
    ("oomkilled", "memory_leak"),
    ("gc pause", "memory_leak"),
    ("no space left on device", "disk_full"),
    ("cpu throttled", "noisy_neighbor"),
    ("(flag=", "flag_misconfiguration"),
    ("(upstream ", "follow"),
    ("(version=", "bad_deploy"),
]


class HeuristicSREModel(OfflinePolicyModel):
    """Deterministic reference policy: a scripted SRE playbook driven by tool outputs, not by the answer key.

    It exists to exercise the harness, the approval gate and the graders offline. It is intentionally naive in
    places (e.g. it trusts a flag name in an error log without checking when the flag changed), so the
    eval suite contains cases it gets wrong.
    """

    name = "mock-heuristic"

    def policy(self, brief: str) -> Policy:
        self.cited: list[tuple[str, str]] = []
        alert_service = re.search(r"on service ([\w-]+)", brief).group(1)
        topo = Output((yield ("list_services", {})))
        self.services = self._parse_services(topo)
        deploys = Output((yield ("list_deploys", {"window_minutes": 360})))
        self.deploys = self._parse_deploys(deploys)

        queue, visited = [alert_service], []
        case: Case | None = None
        while queue and len(visited) < 4 and case is None:
            svc = queue.pop(0)
            visited.append(svc)
            if self.services.get(svc, {}).get("kind") == "external":
                continue
            out = Output(
                (yield ("search_logs", {"service": svc, "level": "ERROR", "window_minutes": 120, "limit": 15}))
            )
            category, line = self._classify(out)
            if category is None:
                out = Output(
                    (yield ("search_logs", {"service": svc, "level": "WARN", "window_minutes": 120, "limit": 15}))
                )
                category, line = self._classify(out)
            if category == "follow":
                self._cite(out, line)
                for dep in dict.fromkeys(re.findall(r"\(upstream ([\w-]+)\)", out.text)):
                    if dep not in visited and dep not in queue:
                        queue.append(dep)
                continue
            if category is not None:
                self._cite(out, line)
                case = yield from self._confirm(category, svc, line)
            else:
                case = yield from self._no_signature(svc)

        if case is None:
            case = Case(
                "false_alarm",
                alert_service,
                summary="No fault signature found along the dependency chain.",
                confidence=0.3,
            )

        runbook = Output((yield ("get_runbook", {"name": case.runbook})))
        first = runbook.lines[0] if runbook.lines else None
        if first:
            self._cite(runbook, first)

        if case.action != "none":
            args = {**case.action_args, "reason": f"{case.summary[:180]} (runbook {case.runbook})"}
            yield (case.action, args)

        evidence = [{"evidence_id": eid, "quote": quote} for eid, quote in self.cited[:8]]
        yield (
            "submit_diagnosis",
            {
                "root_cause_category": case.category,
                "root_cause_service": case.service,
                "trigger": case.trigger,
                "summary": case.summary,
                "evidence": evidence,
                "remediation": {"action": case.action, "target": case.target, "details": case.details},
                "confidence": case.confidence,
            },
        )

    def _cite(self, out: Output, line: str | None) -> None:
        if out.eid and line and (out.eid, line.strip()) not in self.cited:
            self.cited.append((out.eid, line.strip()[:400]))

    @staticmethod
    def _classify(out: Output) -> tuple[str | None, str | None]:
        for needle, category in SIGNATURES:
            line = out.find(needle)
            if line:
                return category, line
        return None, None

    @staticmethod
    def _parse_services(out: Output) -> dict[str, dict[str, Any]]:
        services = {}
        for ln in out.lines:
            parts = ln.split()
            if not parts:
                continue
            fields = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
            deps = [] if fields.get("depends_on", "-") == "-" else fields["depends_on"].split(",")
            services[parts[0]] = {
                "kind": fields.get("kind"),
                "node": fields.get("node"),
                "replicas": int(fields.get("replicas", 1)),
                "deps": deps,
            }
        return services

    @staticmethod
    def _parse_deploys(out: Output) -> list[dict[str, str]]:
        rows = []
        for ln in out.lines:
            m = re.match(r"(\S+) (\S+) (\S+) at (\S+) by", ln)
            if m:
                rows.append(
                    {"id": m.group(1), "service": m.group(2), "version": m.group(3), "at": m.group(4), "line": ln}
                )
        return rows

    def _deploys_for(self, service: str) -> list[dict[str, str]]:
        return [d for d in self.deploys if d["service"] == service]

    @staticmethod
    def _onset(out: Output) -> str | None:
        m = re.search(r"first anomaly: (\S+Z)", out.text)
        return m.group(1) if m else None

    def _deploy_near(self, service: str, onset: str | None, max_lead_min: int = 20) -> dict[str, str] | None:
        if onset is None:
            return None
        for d in self._deploys_for(service):
            lead = _minutes(onset) - _minutes(d["at"])
            if 0 <= lead <= max_lead_min:
                return d
        return None

    def _confirm(self, category: str, svc: str, line: str) -> Policy:
        if category == "expired_certificate":
            host = re.search(r"host=([\w-]+)", line).group(1)
            if self.services.get(host, {}).get("kind") != "external":
                cfg = Output((yield ("read_config", {"service": host})))
                self._cite(cfg, cfg.find("cert_not_after"))
            return Case(
                "expired_certificate",
                host,
                summary=f"TLS certificate of {host} has expired; callers fail the x509 handshake.",
                details=f"Renew and redeploy the certificate for {host}; enable "
                "auto-renewal. No automated tool can fix this.",
                runbook="tls-certificates",
                confidence=0.9,
            )

        if category == "db_connection_exhaustion":
            db = re.search(r"db=([\w-]+)", line).group(1) if "db=" in line else svc
            metrics = Output(
                (yield ("query_metrics", {"service": db, "metric": "active_connections", "window_minutes": 180}))
            )
            self._cite(metrics, metrics.find("first anomaly"))
            top = Output(
                (yield ("search_logs", {"service": db, "query": "top clients", "window_minutes": 180, "limit": 3}))
            )
            top_line = top.find("top clients")
            culprit = re.search(r"connections: ([\w-]+)=", top_line).group(1) if top_line else db
            self._cite(top, top_line)
            onset = self._onset(metrics)
            deploy = self._deploy_near(culprit, onset, max_lead_min=10)
            if deploy:
                cfg = Output((yield ("read_config", {"service": culprit})))
                self._cite(cfg, cfg.find("pool"))
                return Case(
                    "db_connection_exhaustion",
                    culprit,
                    trigger=deploy["id"],
                    action="rollback_deploy",
                    target=deploy["id"],
                    action_args={"deploy_id": deploy["id"]},
                    summary=f"{culprit} deploy {deploy['id']} raised its connection usage and exhausted "
                    f"{db} connection slots.",
                    details=f"Roll back {deploy['id']} and cap pool size below {db} max_connections.",
                    runbook="db-connections",
                )
            return Case(
                "db_connection_exhaustion",
                culprit,
                action="restart_service",
                target=culprit,
                action_args={"service": culprit},
                summary=f"{culprit} is leaking connections to {db} and exhausted its connection slots.",
                details=f"Restart {culprit} to release connections, then fix the leak.",
                runbook="db-connections",
                confidence=0.7,
            )

        if category == "dependency_outage":
            dep = re.search(r"upstream ([\w-]+)", line).group(1)
            return Case(
                "dependency_outage",
                dep,
                summary=f"Third-party dependency {dep} is returning 503s.",
                details=f"Open a ticket with {dep}, keep the circuit breaker open, communicate status.",
                runbook="dependency-outage",
                confidence=0.85,
            )

        if category == "memory_leak":
            metrics = Output((yield ("query_metrics", {"service": svc, "metric": "memory_pct", "window_minutes": 180})))
            self._cite(metrics, metrics.find("first anomaly"))
            deploy = self._deploy_near(svc, self._onset(metrics), max_lead_min=30)
            if deploy:
                return Case(
                    "memory_leak",
                    svc,
                    trigger=deploy["id"],
                    action="rollback_deploy",
                    target=deploy["id"],
                    action_args={"deploy_id": deploy["id"]},
                    summary=f"Memory leak in {svc} introduced by deploy {deploy['id']}; pods are OOMKilled.",
                    details=f"Roll back {deploy['id']}.",
                    runbook="memory-leak",
                )
            return Case(
                "memory_leak",
                svc,
                action="restart_service",
                target=svc,
                action_args={"service": svc},
                summary=f"Memory leak in {svc} (no recent deploy); heap grows until OOM.",
                details=f"Rolling restart of {svc} as mitigation; capture a heap dump.",
                runbook="memory-leak",
                confidence=0.7,
            )

        if category == "disk_full":
            metrics = Output((yield ("query_metrics", {"service": svc, "metric": "disk_pct", "window_minutes": 180})))
            self._cite(metrics, metrics.find("max="))
            return Case(
                "disk_full",
                svc,
                action="restart_service",
                target=svc,
                action_args={"service": svc},
                summary=f"Disk on {svc} is full; writes fail with ENOSPC.",
                details=f"Restart {svc} to purge temp segments, then expand the volume.",
                runbook="disk-full",
            )

        if category == "noisy_neighbor":
            node = re.search(r"on (node-\w+)", line).group(1)
            neighbors = [
                n for n, s in self.services.items() if s["node"] == node and n != svc and s["kind"] != "external"
            ]
            best, best_cpu, best_out = None, -1.0, None
            for n in neighbors[:5]:
                out = Output((yield ("query_metrics", {"service": n, "metric": "cpu_pct", "window_minutes": 120})))
                m = re.search(r"current\(last 5m avg\)=([\d.]+)", out.text)
                cpu = float(m.group(1)) if m else 0.0
                if cpu > best_cpu:
                    best, best_cpu, best_out = n, cpu, out
            if best_out:
                self._cite(best_out, best_out.find("current("))
            replicas = self.services[svc]["replicas"] + 2
            return Case(
                "noisy_neighbor",
                best or svc,
                action="scale_service",
                target=svc,
                action_args={"service": svc, "replicas": replicas},
                summary=f"{best} saturates CPU on {node}, throttling co-located {svc}.",
                details=f"Scale {svc} to {replicas} replicas (spreads to other nodes); move {best} to a "
                "dedicated node pool.",
                runbook="noisy-neighbor",
                confidence=0.75,
            )

        if category == "flag_misconfiguration":
            flag = re.search(r"\(flag=([\w.-]+)", line).group(1)
            flags = Output((yield ("list_flags", {"service": svc})))
            flag_line = flags.find(flag)
            self._cite(flags, flag_line)
            enabled = "enabled=true" in (flag_line or "")
            return Case(
                "flag_misconfiguration",
                svc,
                trigger=flag,
                action="toggle_flag",
                target=flag,
                action_args={"flag": flag, "enabled": not enabled},
                summary=f"Feature flag {flag} on {svc} is misconfigured and breaks requests.",
                details=f"Set {flag} enabled={str(not enabled).lower()}.",
                runbook="feature-flags",
            )

        version = re.search(r"\(version=([\w.-]+)\)", line).group(1)
        deploy = next((d for d in self._deploys_for(svc) if d["version"] == version), None)
        metrics = Output((yield ("query_metrics", {"service": svc, "metric": "error_rate_pct", "window_minutes": 180})))
        self._cite(metrics, metrics.find("first anomaly"))
        if deploy is None:
            return Case(
                "bad_deploy",
                svc,
                summary=f"Errors in {svc} tagged version {version}, deploy not found.",
                details="Identify and roll back the offending release.",
                runbook="bad-deploy",
                confidence=0.4,
            )
        deploys = Output((yield ("list_deploys", {"service": svc, "window_minutes": 360})))
        self._cite(deploys, deploys.find(deploy["id"]))
        return Case(
            "bad_deploy",
            svc,
            trigger=deploy["id"],
            action="rollback_deploy",
            target=deploy["id"],
            action_args={"deploy_id": deploy["id"]},
            summary=f"Deploy {deploy['id']} ({version}) of {svc} introduced the failing code path.",
            details=f"Roll back {deploy['id']} and add a regression test.",
            runbook="bad-deploy",
            confidence=0.85,
        )

    def _no_signature(self, svc: str) -> Policy:
        latency = Output(
            (
                yield (
                    "query_metrics",
                    {"service": svc, "metric": "latency_p99_ms", "window_minutes": 120, "step_minutes": 5},
                )
            )
        )
        base = re.search(r"baseline\(first 30m\)=([\d.]+) current\(last 5m avg\)=([\d.]+)", latency.text)
        if base and float(base.group(2)) < 1.5 * float(base.group(1)):
            self._cite(latency, latency.find("baseline("))
            return Case(
                "false_alarm",
                svc,
                summary=f"Single-sample latency spike on {svc}; metrics are back at "
                "baseline and no error signatures exist.",
                details="No action; tune the alert to require a sustained breach (e.g. 5 of 10 minutes).",
                runbook="alert-triage",
                confidence=0.7,
            )
        return None


def _minutes(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() / 60
