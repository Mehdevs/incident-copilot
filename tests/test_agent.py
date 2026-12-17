from __future__ import annotations

from incident_copilot.agent import Agent, Limits
from incident_copilot.audit import AuditLog, read_audit
from incident_copilot.models import ModelResponse, ScriptedModel, Usage

GOOD_DIAGNOSIS = {
    "root_cause_category": "bad_deploy",
    "root_cause_service": "checkout-api",
    "trigger": "d-2041",
    "summary": "Deploy d-2041 introduced a NullPointerException in checkout-api.",
    "evidence": [{"evidence_id": "E1", "quote": "d-2041 checkout-api v2.14.0"}],
    "remediation": {"action": "rollback_deploy", "target": "d-2041", "details": "Roll back d-2041."},
    "confidence": 0.9,
}


def _agent(toolbox, turns, **limits):
    model = ScriptedModel(turns, tokens_per_turn=limits.pop("tokens", None), name=limits.pop("name", "scripted"))
    return Agent(model, toolbox, Limits(**limits), AuditLog(clock=False)), model


def test_completes_with_valid_diagnosis(toolbox):
    agent, _ = _agent(toolbox, [[("list_deploys", {})], [("submit_diagnosis", GOOD_DIAGNOSIS)]])
    run = agent.run()
    assert run.status == "completed"
    assert run.diagnosis.trigger == "d-2041"
    assert run.steps == 2 and len(run.tool_calls) == 2


def test_max_steps(toolbox):
    turns = [[("search_logs", {"window_minutes": i + 1})] for i in range(10)]
    run = _agent(toolbox, turns, max_steps=3)[0].run()
    assert run.status == "max_steps" and run.steps == 3 and run.diagnosis is None


def test_token_budget(toolbox):
    turns = [[("search_logs", {"window_minutes": i + 1})] for i in range(10)]
    run = _agent(toolbox, turns, tokens=(4000, 1000), max_total_tokens=12_000)[0].run()
    assert run.status == "budget_exceeded"
    assert run.steps == 3
    assert run.usage.total == 15_000


def test_cost_budget_uses_model_pricing(toolbox):
    turns = [[("search_logs", {"window_minutes": i + 1})] for i in range(10)]
    agent, _ = _agent(toolbox, turns, tokens=(100_000, 10_000), name="claude-sonnet-5-5", max_cost_usd=0.5)
    run = agent.run()
    assert run.status == "budget_exceeded"
    assert run.steps == 2
    assert abs(run.cost_usd - 2 * (0.2 + 0.1)) < 1e-9


def test_cycle_detection_warns_then_aborts(toolbox):
    call = [("search_logs", {"service": "checkout-api", "level": "ERROR"})]
    run = _agent(toolbox, [call, call, call, call])[0].run()
    assert run.status == "cycle_detected"
    assert run.steps == 3
    assert "identical call already made (see E1)" in run.tool_calls[1].output
    assert run.duplicate_calls == 2
    assert len(run.evidence) == 1


def test_argument_order_does_not_evade_cycle_detector(toolbox):
    a = [("search_logs", {"service": "checkout-api", "level": "ERROR"})]
    b = [("search_logs", {"level": "ERROR", "service": "checkout-api"})]
    run = _agent(toolbox, [a, b, a])[0].run()
    assert run.status == "cycle_detected"


def test_nudge_then_no_answer(toolbox):
    agent, model = _agent(toolbox, ["I think it is the deploy.", "Still thinking."])
    run = agent.run()
    assert run.status == "no_answer" and run.steps == 2
    assert "submit_diagnosis" in model.seen_messages[1][-1]["content"]


def test_invalid_submission_gets_feedback_and_can_retry(toolbox):
    bad = {**GOOD_DIAGNOSIS, "confidence": 7, "evidence": []}
    agent, model = _agent(
        toolbox, [[("list_deploys", {})], [("submit_diagnosis", bad)], [("submit_diagnosis", GOOD_DIAGNOSIS)]]
    )
    run = agent.run()
    assert run.status == "completed" and run.invalid_submissions == 1
    feedback = model.seen_messages[2][-1]["content"][0]
    assert feedback["is_error"] and "invalid diagnosis" in feedback["content"]


def test_refusal_stops_run(toolbox):
    refusal = ModelResponse(content=[], stop_reason="refusal", usage=Usage(10, 0))
    run = _agent(toolbox, [refusal])[0].run()
    assert run.status == "refused"


def test_parallel_tool_calls_return_in_one_message(toolbox):
    agent, model = _agent(
        toolbox, [[("list_services", {}), ("list_deploys", {})], [("submit_diagnosis", GOOD_DIAGNOSIS)]]
    )
    agent.run()
    results = model.seen_messages[1][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_000_0", "toolu_000_1"]


def test_tool_errors_are_returned_not_raised(toolbox):
    agent, model = _agent(
        toolbox, [[("query_metrics", {"service": "ghost", "metric": "rps"})], [("submit_diagnosis", GOOD_DIAGNOSIS)]]
    )
    run = agent.run()
    assert run.tool_calls[0].is_error
    assert model.seen_messages[1][-1]["content"][0]["is_error"] is True


def test_audit_log_jsonl(tmp_path, toolbox):
    path = tmp_path / "audit" / "run.jsonl"
    model = ScriptedModel(
        [
            [("list_deploys", {})],
            [("rollback_deploy", {"deploy_id": "d-2041", "reason": "NPE started with this deploy"})],
            [("submit_diagnosis", GOOD_DIAGNOSIS)],
        ]
    )
    Agent(model, toolbox, Limits(), AuditLog(path, run_id="t")).run()
    events = read_audit(path)
    kinds = [e["event"] for e in events]
    assert kinds[0] == "run_start" and kinds[-1] == "run_end"
    assert kinds.count("model_turn") == 3
    assert "approval" in kinds and "submit" in kinds
    assert [e["seq"] for e in events] == list(range(len(events)))
    approval = next(e for e in events if e["event"] == "approval")
    assert approval["approved"] and approval["action"] == "rollback_deploy:d-2041"
    assert events[-1]["executed_actions"] == ["rollback_deploy:d-2041"]
