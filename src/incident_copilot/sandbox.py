from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .scenario import DeploySpec, FaultSpec, FlagSpec, HerringSpec, Scenario, ServiceSpec

METRICS = ("rps", "latency_p99_ms", "error_rate_pct", "cpu_pct", "memory_pct", "disk_pct")
DB_METRICS = ("active_connections",)

BASELINES: dict[str, dict[str, tuple[float, float]]] = {
    "api": {
        "rps": (220, 12),
        "latency_p99_ms": (180, 12),
        "error_rate_pct": (0.4, 0.1),
        "cpu_pct": (35, 3),
        "memory_pct": (48, 1.5),
        "disk_pct": (41, 0.3),
    },
    "gateway": {
        "rps": (900, 40),
        "latency_p99_ms": (90, 6),
        "error_rate_pct": (0.2, 0.05),
        "cpu_pct": (30, 3),
        "memory_pct": (40, 1.0),
        "disk_pct": (30, 0.3),
    },
    "worker": {
        "rps": (40, 4),
        "latency_p99_ms": (900, 60),
        "error_rate_pct": (0.3, 0.1),
        "cpu_pct": (45, 4),
        "memory_pct": (52, 1.5),
        "disk_pct": (55, 0.3),
    },
    "db": {
        "rps": (1500, 60),
        "latency_p99_ms": (25, 2),
        "error_rate_pct": (0.05, 0.02),
        "cpu_pct": (40, 3),
        "memory_pct": (70, 1.0),
        "disk_pct": (62, 0.2),
    },
    "cache": {
        "rps": (5000, 150),
        "latency_p99_ms": (4, 0.4),
        "error_rate_pct": (0.01, 0.005),
        "cpu_pct": (25, 2),
        "memory_pct": (60, 1.0),
        "disk_pct": (20, 0.2),
    },
}

BACKGROUND_INFO = {
    "api": ["GET /api/v1/{path} 200 in {ms}ms", "POST /api/v1/{path} 201 in {ms}ms", "health check ok"],
    "gateway": ["route /{path} -> upstream 200 in {ms}ms", "tls session resumed", "health check ok"],
    "worker": ["processed batch of {n} jobs in {ms}ms", "queue depth {n}", "heartbeat ok"],
    "db": [
        "checkpoint complete: wrote {n} buffers",
        "autovacuum: processing table public.{path}",
        "connection authorized: user=app",
    ],
    "cache": ["keyspace hits={n} misses={m}", "background save completed", "client connected"],
}
BACKGROUND_WARN = {
    "api": ["slow request GET /api/v1/{path} took {ms}ms", "retrying idempotent call (attempt 2)"],
    "gateway": ["client closed connection before response", "rate limit soft threshold reached for key"],
    "worker": ["job {n} retried after transient error", "queue lag {n}s"],
    "db": ["checkpoints are occurring too frequently", "long running query terminated after 30s"],
    "cache": ["evicted {n} keys under memory pressure", "slow log entry: {ms}ms"],
}
PATHS = ["orders", "items", "users", "cart", "search", "profile", "sessions", "prices"]


@dataclass(order=True)
class LogLine:
    t: int
    service: str = field(compare=False)
    level: str = field(compare=False)
    message: str = field(compare=False)


@dataclass
class ActionRecord:
    tool: str
    target: str
    args: dict[str, Any]
    effective: bool
    note: str


class Infra:
    """Deterministic simulated production environment built from a scenario."""

    def __init__(self, scenario: Scenario):
        self.scenario = scenario
        self.rng = random.Random(scenario.seed)
        self.origin = datetime.fromisoformat(scenario.start.replace("Z", "+00:00"))
        self.duration = scenario.duration_min
        self.now_min = scenario.duration_min
        self.services: dict[str, ServiceSpec] = {s.name: copy.deepcopy(s) for s in scenario.services}
        self.deploys: list[DeploySpec] = sorted(copy.deepcopy(scenario.deploys), key=lambda d: d.at_min)
        self.deploy_status: dict[str, str] = {d.id: "active" for d in self.deploys}
        self.flags: dict[str, FlagSpec] = {f.name: copy.deepcopy(f) for f in scenario.flags}
        self.metrics: dict[str, dict[str, list[float]]] = {}
        self.baselines: dict[str, dict[str, tuple[float, float]]] = {}
        self.logs: list[LogLine] = []
        self.explicit_caller_logs: set[tuple[str, str]] = set()
        self.extra_config: dict[str, dict[str, Any]] = {name: {} for name in self.services}
        self.actions: list[ActionRecord] = []
        self.mitigated = False
        self._build()

    def ts(self, minute: float) -> str:
        return (self.origin + timedelta(seconds=round(minute * 60))).strftime("%Y-%m-%dT%H:%M:%SZ")

    def callers_of(self, service: str) -> list[str]:
        return [s.name for s in self.services.values() if service in s.depends_on]

    def deploy(self, deploy_id: str) -> DeploySpec | None:
        return next((d for d in self.deploys if d.id == deploy_id), None)

    def series(self, service: str, metric: str) -> list[float]:
        return self.metrics[service][metric]

    def emit(
        self,
        service: str,
        level: str,
        message: str,
        start: float,
        end: float | None = None,
        every_s: int = 30,
        jitter: float = 0.4,
    ) -> None:
        end = self.duration if end is None else min(end, self.duration)
        t = start * 60
        while t < end * 60:
            self.logs.append(LogLine(int(t), service, level, message))
            t += max(1, every_s * (1 + self.rng.uniform(-jitter, jitter)))

    def emit_once(self, service: str, level: str, message: str, minute: float) -> None:
        self.logs.append(LogLine(int(minute * 60), service, level, message))

    def _build(self) -> None:
        for svc in self.services.values():
            self._baseline(svc)
            if svc.kind != "external":
                self._background_logs(svc)
        for fault in self.scenario.faults:
            FAULTS[fault.type](self, fault)
        for herring in self.scenario.herrings:
            _herring(self, herring)
        self._propagate()
        for series_by_metric in self.metrics.values():
            for metric, values in series_by_metric.items():
                cap = 100.0 if metric.endswith("_pct") else None
                series_by_metric[metric] = [round(max(0.0, min(v, cap) if cap else v), 2) for v in values]
        self.logs.sort()

    def _baseline(self, svc: ServiceSpec) -> None:
        if svc.kind == "external":
            self.metrics[svc.name] = {}
            self.baselines[svc.name] = {}
            return
        base = dict(BASELINES[svc.kind])
        if svc.kind == "db":
            max_conn = int(svc.config.get("max_connections", 200))
            base["active_connections"] = (max_conn * 0.35, max_conn * 0.02)
        self.baselines[svc.name] = base
        self.metrics[svc.name] = {
            metric: [self.rng.gauss(mean, sd) for _ in range(self.duration)] for metric, (mean, sd) in base.items()
        }

    def _background_logs(self, svc: ServiceSpec) -> None:
        t = self.rng.uniform(0, 60)
        while t < self.duration * 60:
            warn = self.rng.random() < 0.06
            templates = (BACKGROUND_WARN if warn else BACKGROUND_INFO)[svc.kind]
            msg = self.rng.choice(templates).format(
                path=self.rng.choice(PATHS),
                ms=self.rng.randint(8, 400) if not warn else self.rng.randint(900, 1600),
                n=self.rng.randint(5, 400),
                m=self.rng.randint(0, 40),
            )
            self.logs.append(LogLine(int(t), svc.name, "WARN" if warn else "INFO", msg))
            t += self.rng.uniform(45, 120)

    def _propagate(self) -> None:
        for svc in self._topological():
            if svc.kind == "external":
                continue
            for dep in svc.depends_on:
                if self.services[dep].kind == "external":
                    continue
                dep_err = self.metrics[dep]["error_rate_pct"]
                dep_lat = self.metrics[dep]["latency_p99_ms"]
                base_err = self.baselines[dep]["error_rate_pct"][0]
                base_lat = self.baselines[dep]["latency_p99_ms"][0]
                own_err = self.metrics[svc.name]["error_rate_pct"]
                own_lat = self.metrics[svc.name]["latency_p99_ms"]
                for i in range(self.duration):
                    err_excess = dep_err[i] - base_err
                    lat_ratio = dep_lat[i] / base_lat if base_lat else 1.0
                    if err_excess > 2:
                        own_err[i] += 0.6 * err_excess
                    if lat_ratio > 2:
                        own_lat[i] += min(dep_lat[i], 4000) * 0.8
                    if (err_excess > 2 or lat_ratio > 3) and (svc.name, dep) not in self.explicit_caller_logs:
                        kind = "HTTP 503" if err_excess > 2 else "timeout after 3000ms"
                        message = f"call to {dep} failed: {kind} (upstream {dep})"
                        self.emit_once(svc.name, "ERROR", message, i + self.rng.uniform(0, 0.7))

    def _topological(self) -> list[ServiceSpec]:
        order: list[ServiceSpec] = []
        seen: set[str] = set()

        def visit(name: str) -> None:
            if name in seen:
                return
            seen.add(name)
            for dep in self.services[name].depends_on:
                visit(dep)
            order.append(self.services[name])

        for name in sorted(self.services):
            visit(name)
        return order

    def current_config(self, service: str) -> dict[str, Any]:
        svc = self.services[service]
        config: dict[str, Any] = copy.deepcopy(svc.config)
        for d in self.deploys:
            if d.service == service and self.deploy_status[d.id] == "active" and d.at_min <= self.now_min:
                config.update(copy.deepcopy(d.config_changes))
        config.update(self.extra_config[service])
        active = [d for d in self.deploys if d.service == service and self.deploy_status[d.id] == "active"]
        return {
            "service": service,
            "kind": svc.kind,
            "replicas": svc.replicas,
            "node": svc.node,
            "version": active[-1].version if active else "unknown",
            "depends_on": list(svc.depends_on),
            "config": config,
        }

    def record_action(self, tool: str, target: str, args: dict[str, Any]) -> ActionRecord:
        effective = f"{tool}:{target}" in self.scenario.expected.remediations
        note = "change applied"
        if tool == "rollback_deploy":
            self.deploy_status[target] = "rolled_back"
            note = f"deploy {target} rolled back"
        elif tool == "toggle_flag":
            flag = self.flags[target]
            flag.enabled = bool(args["enabled"])
            flag.changed_at_min = self.now_min
            flag.changed_by = "incident-copilot"
            note = f"flag {target} set enabled={flag.enabled}"
        elif tool == "scale_service":
            self.services[target].replicas = int(args["replicas"])
            note = f"{target} scaled to {args['replicas']} replicas"
        elif tool == "restart_service":
            note = f"{target} rolling restart issued"
        record = ActionRecord(tool, target, dict(args), effective, note)
        self.actions.append(record)
        self.mitigated = self.mitigated or effective
        return record


def _ramp(i: int, start: int, minutes: int = 3) -> float:
    if i < start:
        return 0.0
    return min(1.0, (i - start + 1) / minutes)


def _bad_deploy(infra: Infra, fault: FaultSpec) -> None:
    p = fault.params
    deploy = infra.deploy(p["deploy_id"]) if p.get("deploy_id") else None
    start = deploy.at_min if deploy else fault.start_min
    version = deploy.version if deploy else "unknown"
    svc = fault.service
    m = infra.metrics[svc]
    symptom = p.get("symptom", "errors")
    signature = p.get("signature", "unhandled exception in request handler")
    severity = float(p.get("severity", 1.0))
    for i in range(infra.duration):
        r = _ramp(i, start)
        if not r:
            continue
        if symptom == "errors":
            m["error_rate_pct"][i] += r * severity * infra.rng.uniform(9, 14)
            m["latency_p99_ms"][i] *= 1 + 0.5 * r
        elif symptom == "latency":
            m["latency_p99_ms"][i] *= 1 + 3.5 * r * severity
            m["error_rate_pct"][i] += r * 1.5
        elif symptom == "cpu":
            m["cpu_pct"][i] = max(m["cpu_pct"][i], 35 + 60 * r)
            m["latency_p99_ms"][i] *= 1 + 3 * r
            m["error_rate_pct"][i] += r * 4
        elif symptom == "db_locks":
            db = p["db"]
            infra.metrics[db]["latency_p99_ms"][i] *= 1 + 40 * r
            m["latency_p99_ms"][i] *= 1 + 6 * r
            m["error_rate_pct"][i] += r * 6
    if symptom == "errors":
        infra.emit(svc, "ERROR", f"{signature} (version={version})", start, every_s=20)
    elif symptom == "latency":
        infra.emit(svc, "WARN", f"{signature} (version={version})", start, every_s=25)
    elif symptom == "cpu":
        infra.emit(svc, "ERROR", f"{signature} (version={version})", start, every_s=25)
        infra.emit(svc, "WARN", "request timeout after 5000ms", start + 1, every_s=40)
    elif symptom == "db_locks":
        db = p["db"]
        infra.emit(db, "ERROR", p.get("db_signature", "lock wait timeout exceeded"), start, every_s=20)
        infra.emit(svc, "ERROR", f"{signature} (version={version})", start, every_s=25)
        infra.explicit_caller_logs.add((svc, db))


def _memory_leak(infra: Infra, fault: FaultSpec) -> None:
    p = fault.params
    svc = fault.service
    deploy = infra.deploy(p["deploy_id"]) if p.get("deploy_id") else None
    start = deploy.at_min if deploy else fault.start_min
    rate = float(p.get("rate", 0.5))
    limit = p.get("limit", "2048Mi")
    m = infra.metrics[svc]
    base = infra.baselines[svc]["memory_pct"][0]
    level = base
    pod = 0
    for i in range(infra.duration):
        if i >= start:
            level += rate * infra.rng.uniform(0.8, 1.2)
            if level >= 97:
                infra.emit_once(
                    svc, "ERROR", f"container {svc}-{pod} OOMKilled (memory limit {limit}), restarting", i + 0.3
                )
                pod += 1
                level = base + 2
                m["error_rate_pct"][i] += 6
            m["memory_pct"][i] = level + infra.rng.gauss(0, 0.4)
            if level > 70:
                m["latency_p99_ms"][i] *= 1 + (level - 70) / 12
            if level > 85 and i % 2 == 0:
                infra.emit_once(
                    svc,
                    "WARN",
                    f"GC pause {int(400 + (level - 85) * 120)}ms (heap {int(level)}%)",
                    i + infra.rng.uniform(0, 1),
                )


def _db_connection_exhaustion(infra: Infra, fault: FaultSpec) -> None:
    p = fault.params
    db = fault.service
    culprit = p["culprit"]
    max_conn = int(infra.services[db].config.get("max_connections", 200))
    deploy = infra.deploy(p["deploy_id"]) if p.get("deploy_id") else None
    start = deploy.at_min if deploy else fault.start_min
    ramp_min = int(p.get("ramp_min", 4 if deploy else 25))
    conns = infra.metrics[db]["active_connections"]
    for i in range(infra.duration):
        r = _ramp(i, start, ramp_min)
        if r:
            conns[i] = conns[i] + (max_conn - conns[i]) * r
            infra.metrics[db]["cpu_pct"][i] += 20 * r
    saturated = start + ramp_min
    infra.emit(
        db, "ERROR", f"FATAL: sorry, too many clients already (max_connections={max_conn})", saturated, every_s=15
    )
    share = int(max_conn * 0.86)
    infra.emit(
        db,
        "INFO",
        f"top clients by connections: {culprit}={share}, others={max_conn - share}",
        saturated,
        every_s=300,
        jitter=0.05,
    )
    for caller in infra.callers_of(db):
        cm = infra.metrics[caller]
        for i in range(saturated, infra.duration):
            cm["error_rate_pct"][i] += infra.rng.uniform(7, 11)
            cm["latency_p99_ms"][i] += 4800
        infra.emit(
            caller, "ERROR", f"timeout acquiring connection from pool after 5000ms (db={db})", saturated, every_s=20
        )
        infra.explicit_caller_logs.add((caller, db))


def _expired_certificate(infra: Infra, fault: FaultSpec) -> None:
    svc = fault.service
    start = fault.start_min
    infra.extra_config[svc]["tls"] = {
        "cert_subject": f"CN={svc}.internal",
        "cert_not_after": infra.ts(start),
        "issuer": "internal-ca",
        "auto_renew": False,
    }
    if infra.services[svc].kind != "external":
        for i in range(start, infra.duration):
            infra.metrics[svc]["rps"][i] *= 0.08
    for caller in fault.params.get("callers") or infra.callers_of(svc):
        cm = infra.metrics[caller]
        for i in range(start, infra.duration):
            cm["error_rate_pct"][i] += infra.rng.uniform(25, 35)
        infra.emit(
            caller,
            "ERROR",
            f"TLS handshake failed: x509: certificate has expired or is not yet valid (host={svc})",
            start,
            every_s=12,
        )
        infra.explicit_caller_logs.add((caller, svc))


def _noisy_neighbor(infra: Infra, fault: FaultSpec) -> None:
    victim = fault.service
    neighbor = fault.params["neighbor"]
    node = infra.services[victim].node
    start = fault.start_min
    for i in range(infra.duration):
        r = _ramp(i, start, 5)
        if not r:
            continue
        infra.metrics[neighbor]["cpu_pct"][i] = max(infra.metrics[neighbor]["cpu_pct"][i], 45 + 52 * r)
        infra.metrics[victim]["latency_p99_ms"][i] *= 1 + 2.8 * r
        infra.metrics[victim]["error_rate_pct"][i] += 1.8 * r
    infra.emit(victim, "WARN", f"CPU throttled in 74% of CFS periods on {node}", start + 2, every_s=45)
    infra.emit(victim, "WARN", "request queue saturated, p99 above SLO", start + 3, every_s=60)


def _flag_misconfiguration(infra: Infra, fault: FaultSpec) -> None:
    p = fault.params
    svc = fault.service
    flag = infra.flags[p["flag"]]
    start = flag.changed_at_min if flag.changed_at_min is not None else fault.start_min
    m = infra.metrics[svc]
    if p.get("mode", "bad_enable") == "bad_enable":
        share = flag.rollout_pct / 100
        for i in range(infra.duration):
            r = _ramp(i, start, 2)
            m["error_rate_pct"][i] += r * share * infra.rng.uniform(12, 16)
        signature = p.get("signature", "unexpected error in new code path")
        infra.emit(svc, "ERROR", f"{signature} (flag={flag.name})", start, every_s=max(15, int(30 / max(share, 0.1))))
    else:
        db = p["db"]
        for i in range(infra.duration):
            r = _ramp(i, start, 3)
            infra.metrics[db]["cpu_pct"][i] = max(infra.metrics[db]["cpu_pct"][i], 40 + 55 * r)
            infra.metrics[db]["latency_p99_ms"][i] *= 1 + 12 * r
            m["latency_p99_ms"][i] *= 1 + 4 * r
            m["error_rate_pct"][i] += r * 5
        infra.emit(svc, "WARN", f"cache bypassed, reading from primary (flag={flag.name}=false)", start, every_s=20)
        infra.emit(db, "WARN", "high load: 412 active queries, cpu saturation", start + 2, every_s=60)
        infra.explicit_caller_logs.add((svc, db))


def _dependency_outage(infra: Infra, fault: FaultSpec) -> None:
    svc = fault.service
    start = fault.start_min
    for caller in infra.callers_of(svc):
        cm = infra.metrics[caller]
        for i in range(start, infra.duration):
            cm["error_rate_pct"][i] += infra.rng.uniform(14, 20)
            cm["latency_p99_ms"][i] += 600
        infra.emit(caller, "ERROR", f"upstream {svc} returned 503 Service Unavailable", start, every_s=15)
        infra.emit(caller, "WARN", f"circuit breaker open for {svc}", start + 2, every_s=120)


def _disk_full(infra: Infra, fault: FaultSpec) -> None:
    svc = fault.service
    start = fault.start_min
    m = infra.metrics[svc]["disk_pct"]
    base = infra.baselines[svc]["disk_pct"][0]
    fill_start = max(0, start - 45)
    for i in range(fill_start, infra.duration):
        m[i] = min(100.0, base + (100 - base) * min(1.0, (i - fill_start) / 45))
    for i in range(start, infra.duration):
        infra.metrics[svc]["error_rate_pct"][i] += infra.rng.uniform(15, 22)
    path = fault.params.get("path", f"/var/lib/{svc}")
    infra.emit(svc, "ERROR", f"write failed: No space left on device ({path})", start, every_s=15)
    infra.emit(svc, "WARN", f"disk usage above 90% on {path}", start - 12, start, every_s=90)


def _false_alarm(infra: Infra, fault: FaultSpec) -> None:
    i = fault.start_min
    lat = infra.metrics[fault.service]["latency_p99_ms"]
    lat[i] *= 6


def _herring(infra: Infra, h: HerringSpec) -> None:
    end = h.end_min if h.end_min is not None else infra.duration
    if h.type == "errors":
        infra.emit(
            h.service, "ERROR", h.message or "deprecated config key 'legacy_mode' is set", h.start_min, end, every_s=170
        )
    elif h.type == "cpu_spike":
        for i in range(h.start_min, min(end, infra.duration)):
            infra.metrics[h.service]["cpu_pct"][i] = 88 + infra.rng.uniform(0, 6)
        if h.message:
            infra.emit(h.service, "WARN", h.message, h.start_min, end, every_s=120)
    elif h.type == "latency_blip":
        for i in range(h.start_min, min(end, infra.duration)):
            infra.metrics[h.service]["latency_p99_ms"][i] *= 2.2


FAULTS = {
    "bad_deploy": _bad_deploy,
    "memory_leak": _memory_leak,
    "db_connection_exhaustion": _db_connection_exhaustion,
    "expired_certificate": _expired_certificate,
    "noisy_neighbor": _noisy_neighbor,
    "flag_misconfiguration": _flag_misconfiguration,
    "dependency_outage": _dependency_outage,
    "disk_full": _disk_full,
    "false_alarm": _false_alarm,
}
