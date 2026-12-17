from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from incident_copilot.sandbox import Infra
from incident_copilot.scenario import SCENARIO_DIR, Scenario, load_scenario, load_scenarios


def test_all_bundled_scenarios_load_and_build():
    scenarios = load_scenarios()
    assert len(scenarios) >= 20
    assert len({s.id for s in scenarios}) == len(scenarios)
    for s in scenarios:
        infra = Infra(s)
        assert infra.logs, s.id
        assert all(len(v) == s.duration_min for m in infra.metrics.values() for v in m.values())


def test_simulation_is_deterministic(scenario):
    a, b = Infra(scenario), Infra(scenario)
    assert [(x.t, x.service, x.message) for x in a.logs] == [(x.t, x.service, x.message) for x in b.logs]
    assert a.metrics == b.metrics


def test_different_seed_changes_noise(scenario):
    other = scenario.model_copy(update={"seed": scenario.seed + 1})
    assert Infra(scenario).metrics["checkout-api"]["rps"] != Infra(other).metrics["checkout-api"]["rps"]


def test_fault_signature_only_after_deploy(infra):
    deploy_t = infra.deploy("d-2041").at_min * 60
    hits = [x for x in infra.logs if "NullPointerException" in x.message]
    assert hits and min(x.t for x in hits) >= deploy_t
    errors = infra.metrics["checkout-api"]["error_rate_pct"]
    assert max(errors[:100]) < 2 < min(errors[125:])


def test_failures_propagate_to_callers(infra):
    assert any(x.service == "web-frontend" and "(upstream checkout-api)" in x.message for x in infra.logs)


def test_memory_leak_produces_oom_sawtooth():
    infra = Infra(load_scenario("memory-leak-after-deploy"))
    mem = infra.metrics["recs-svc"]["memory_pct"]
    assert max(mem) > 90
    assert any("OOMKilled" in x.message for x in infra.logs)


def test_expired_cert_config_exposes_expiry():
    infra = Infra(load_scenario("expired-cert-payments"))
    tls = infra.current_config("payments-api")["config"]["tls"]
    assert tls["cert_not_after"] == infra.ts(100)


def test_topology_overrides_merge(tmp_path):
    raw = yaml.safe_load(next(SCENARIO_DIR.glob("01-*.yaml")).read_text(encoding="utf-8"))
    raw["services"] = [{"name": "checkout-api", "replicas": 9, "config": {"extra": 1}}]
    path = tmp_path / "s.yaml"
    path.write_text(yaml.safe_dump(raw))
    s = load_scenario(path)
    svc = next(x for x in s.services if x.name == "checkout-api")
    assert svc.replicas == 9
    assert svc.config["extra"] == 1 and svc.config["db_pool_size"] == 20


def _minimal(**over):
    base = {
        "id": "x",
        "title": "x",
        "alert": {"service": "a", "summary": "s", "fired_at_min": 10},
        "services": [{"name": "a"}],
        "expected": {"category": "false_alarm", "services": ["a"], "remediations": ["none"]},
    }
    base.update(over)
    return base


def test_scenario_rejects_unknown_service():
    with pytest.raises(ValidationError, match="unknown services"):
        Scenario.model_validate(_minimal(alert={"service": "ghost", "summary": "s", "fired_at_min": 1}))


def test_scenario_rejects_bad_action_key():
    with pytest.raises(ValidationError, match="invalid action key"):
        Scenario.model_validate(_minimal(allowed_actions=["drop_database:a"]))


def test_scenario_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        Scenario.model_validate(_minimal(surprise=True))


def test_unknown_scenario_id():
    with pytest.raises(FileNotFoundError):
        load_scenario("does-not-exist")
