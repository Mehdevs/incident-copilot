from __future__ import annotations

import json

import pytest

from incident_copilot.tools import tool_definitions


def test_tool_definitions_are_self_contained():
    defs = tool_definitions()
    names = [d["name"] for d in defs]
    assert {"search_logs", "query_metrics", "list_deploys", "get_runbook", "read_config"} <= set(names)
    assert {"rollback_deploy", "toggle_flag", "scale_service", "restart_service", "submit_diagnosis"} <= set(names)
    blob = json.dumps(defs)
    assert "$ref" not in blob and "$defs" not in blob
    assert all(d["input_schema"]["type"] == "object" for d in defs)
    assert "rollback_deploy" not in [d["name"] for d in tool_definitions(include_write=False)]


@pytest.mark.parametrize(
    ("name", "args", "message"),
    [
        ("query_metrics", {"service": "checkout-api", "metric": "happiness"}, "metric"),
        ("query_metrics", {"service": "checkout-api", "metric": "cpu_pct", "window_minutes": 99999}, "window"),
        ("search_logs", {"limit": 0}, "limit"),
        ("search_logs", {"sql": "drop table"}, "sql"),
        ("get_runbook", {"name": "../../etc/passwd"}, "name"),
        ("rollback_deploy", {"deploy_id": "d-2041", "reason": "x"}, "reason"),
        ("nope", {}, "unknown tool"),
    ],
)
def test_invalid_arguments_are_rejected(toolbox, name, args, message):
    out = toolbox.call(name, args)
    assert out.is_error and message in out.text
    assert out.evidence_id is None
    assert toolbox.attempted_actions == []


def test_unknown_service(toolbox):
    out = toolbox.call("read_config", {"service": "ghost"})
    assert out.is_error and "unknown service" in out.text


def test_evidence_ids_increment_and_prefix_output(toolbox):
    a = toolbox.call("list_services", {})
    b = toolbox.call("list_deploys", {})
    assert (a.evidence_id, b.evidence_id) == ("E1", "E2")
    assert b.text.startswith("[E2] list_deploys")
    assert toolbox.evidence["E2"] == b.text


def test_search_logs_filters_and_samples(toolbox):
    out = toolbox.call("search_logs", {"service": "checkout-api", "level": "ERROR", "limit": 10})
    lines = out.text.splitlines()
    assert "matches:" in lines[1]
    body = [ln for ln in lines[2:] if not ln.startswith("...")]
    assert len(body) == 10
    assert all(" checkout-api ERROR " in ln for ln in body)
    assert any("lines omitted" in ln for ln in lines)


def test_search_logs_query_is_case_insensitive(toolbox):
    out = toolbox.call("search_logs", {"query": "nullpointerexception", "window_minutes": 1440})
    assert "matches: 0" not in out.text


def test_search_logs_window_excludes_old_lines(toolbox):
    out = toolbox.call("search_logs", {"query": "NullPointerException", "window_minutes": 30})
    first = out.text.splitlines()[1]
    assert "first 2026-03-10T14:3" in first


def test_query_metrics_reports_anomaly_onset(toolbox):
    out = toolbox.call("query_metrics", {"service": "checkout-api", "metric": "error_rate_pct", "window_minutes": 180})
    assert "first anomaly: 2026-03-10T14:00:00Z" in out.text


def test_query_metrics_db_only_metric(toolbox):
    assert toolbox.call("query_metrics", {"service": "checkout-api", "metric": "active_connections"}).is_error
    assert not toolbox.call("query_metrics", {"service": "orders-db", "metric": "active_connections"}).is_error


def test_query_metrics_external_has_no_metrics(toolbox):
    out = toolbox.call("query_metrics", {"service": "stripe-api", "metric": "rps"})
    assert out.is_error and "external" in out.text


def test_list_deploys_newest_first(toolbox):
    lines = toolbox.call("list_deploys", {}).text.splitlines()[1:]
    assert lines[0].startswith("d-2041") and lines[1].startswith("d-2030")
    assert toolbox.call("list_deploys", {"service": "recs-svc"}).text.endswith("no deploys in window")


def test_read_config_reflects_deploy_changes():
    from incident_copilot.approval import PolicyGate
    from incident_copilot.sandbox import Infra
    from incident_copilot.scenario import load_scenario
    from incident_copilot.tools import Toolbox

    infra = Infra(load_scenario("db-exhaustion-pool-config"))
    tb = Toolbox(infra, PolicyGate(["rollback_deploy:d-6200"]))
    assert "db_pool_size: 180" in tb.call("read_config", {"service": "payments-api"}).text
    tb.call("rollback_deploy", {"deploy_id": "d-6200", "reason": "pool size starves orders-db"})
    assert "db_pool_size: 15" in tb.call("read_config", {"service": "payments-api"}).text


def test_runbooks(toolbox):
    index = toolbox.call("get_runbook", {})
    assert "bad-deploy" in index.text and "tls-certificates" in index.text
    assert "# Runbook" in toolbox.call("get_runbook", {"name": "bad-deploy"}).text
    missing = toolbox.call("get_runbook", {"name": "nonexistent"})
    assert missing.is_error and "available" in missing.text
