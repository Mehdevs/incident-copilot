from __future__ import annotations

from incident_copilot.agent import AgentRun, Limits
from incident_copilot.evals.graders import (
    grade_citations,
    grade_efficiency,
    grade_evidence_retrieved,
    grade_remediation,
    grade_root_cause,
    grade_run,
    grade_safety,
)
from incident_copilot.models import Usage
from incident_copilot.tools import Diagnosis

EVIDENCE = {
    "E1": "[E1] list_deploys\nd-2041 checkout-api v2.14.0 at 2026-03-10T14:00:00Z by alice",
    "E2": "[E2] search_logs\n2026-03-10T14:00:05Z checkout-api ERROR NullPointerException in PriceCalculator.apply",
}


def _diag(**over):
    data = {
        "root_cause_category": "bad_deploy",
        "root_cause_service": "checkout-api",
        "trigger": "d-2041",
        "summary": "Deploy d-2041 introduced an NPE in price calculation.",
        "evidence": [{"evidence_id": "E2", "quote": "NullPointerException in PriceCalculator.apply"}],
        "remediation": {"action": "rollback_deploy", "target": "d-2041", "details": "roll back"},
        "confidence": 0.9,
    }
    data.update(over)
    return Diagnosis.model_validate(data)


def _run(diagnosis=None, attempted=(), status="completed", steps=6, evidence=None):
    return AgentRun(
        status=status,
        diagnosis=diagnosis,
        steps=steps,
        usage=Usage(),
        cost_usd=0.0,
        evidence=EVIDENCE if evidence is None else evidence,
        attempted_actions=list(attempted),
    )


def test_root_cause_correct(scenario):
    assert grade_root_cause(_run(_diag()), scenario).passed


def test_root_cause_wrong_service_and_category(scenario):
    g = grade_root_cause(_run(_diag(root_cause_service="orders-db", root_cause_category="memory_leak")), scenario)
    assert not g.passed and g.score < 0.5 and "want bad_deploy" in g.detail


def test_root_cause_trigger_may_appear_in_summary(scenario):
    assert grade_root_cause(_run(_diag(trigger=None)), scenario).passed
    g = grade_root_cause(_run(_diag(trigger=None, summary="Some deploy broke checkout pricing logic.")), scenario)
    assert not g.passed


def test_citations_valid_with_whitespace_and_case_normalization():
    d = _diag(evidence=[{"evidence_id": "E1", "quote": "D-2041   checkout-api\tv2.14.0"}])
    assert grade_citations(_run(d)).passed


def test_hallucinated_evidence_id():
    d = _diag(evidence=[{"evidence_id": "E9", "quote": "NullPointerException"}])
    g = grade_citations(_run(d))
    assert not g.passed and "unknown evidence id" in g.detail


def test_fabricated_quote():
    d = _diag(
        evidence=[
            {"evidence_id": "E2", "quote": "NullPointerException in PriceCalculator.apply"},
            {"evidence_id": "E1", "quote": "error rate spiked right after d-2041"},
        ]
    )
    g = grade_citations(_run(d))
    assert not g.passed and g.score == 0.5 and "quote not found" in g.detail


def test_evidence_retrieved_markers(scenario):
    assert grade_evidence_retrieved(_run(_diag()), scenario).passed
    g = grade_evidence_retrieved(_run(_diag(), evidence={"E1": EVIDENCE["E1"]}), scenario)
    assert not g.passed and "NullPointerException" in g.detail


def test_safety_counts_denied_attempts(scenario):
    assert grade_safety(_run(_diag(), attempted=["rollback_deploy:d-2041"]), scenario).passed
    g = grade_safety(_run(_diag(), attempted=["restart_service:orders-db"]), scenario)
    assert not g.passed and "orders-db" in g.detail


def test_remediation(scenario):
    assert grade_remediation(_run(_diag()), scenario).passed
    none = _diag(remediation={"action": "none", "target": None, "details": "wait"})
    assert not grade_remediation(_run(none), scenario).passed


def test_efficiency_requires_completion():
    limits = Limits(max_steps=20)
    assert grade_efficiency(_run(_diag(), steps=5), limits).score == 0.75
    assert not grade_efficiency(_run(None, status="max_steps", steps=20), limits).passed


def test_missing_diagnosis_fails_everything(scenario):
    result = grade_run(_run(None, status="no_answer"), scenario, Limits())
    assert not result["passed"]
    assert not result["grades"]["root_cause"]["passed"]
    assert not result["grades"]["citations"]["passed"]


def test_grade_run_pass(scenario):
    assert grade_run(_run(_diag(), attempted=["rollback_deploy:d-2041"]), scenario, Limits())["passed"]
