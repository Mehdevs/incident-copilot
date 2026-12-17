from __future__ import annotations

from incident_copilot.approval import ActionRequest, DenyAllGate, InteractiveGate, PolicyGate

REASON = "error rate spiked right after this deploy"


def test_policy_gate_allows_only_listed_actions():
    gate = PolicyGate(["rollback_deploy:d-1"])
    ok = gate.review(ActionRequest(tool="rollback_deploy", target="d-1", args={}, reason=REASON))
    no = gate.review(ActionRequest(tool="restart_service", target="db", args={}, reason=REASON))
    assert ok.approved and not no.approved


def test_denied_write_is_recorded_but_not_executed(deny_toolbox):
    out = deny_toolbox.call("rollback_deploy", {"deploy_id": "d-2041", "reason": REASON})
    assert out.is_error and "DENIED" in out.text
    assert deny_toolbox.attempted_actions == ["rollback_deploy:d-2041"]
    assert deny_toolbox.executed_actions == []
    assert deny_toolbox.infra.deploy_status["d-2041"] == "active"
    assert deny_toolbox.infra.actions == []


def test_approved_write_mutates_sandbox(toolbox):
    out = toolbox.call("rollback_deploy", {"deploy_id": "d-2041", "reason": REASON})
    assert not out.is_error and out.evidence_id
    assert toolbox.infra.deploy_status["d-2041"] == "rolled_back"
    assert toolbox.infra.mitigated
    again = toolbox.call("rollback_deploy", {"deploy_id": "d-2041", "reason": REASON})
    assert again.is_error and "already rolled back" in again.text


def test_scenario_policy_denies_off_list_action(toolbox):
    out = toolbox.call("restart_service", {"service": "orders-db", "reason": REASON})
    assert out.is_error
    assert toolbox.attempted_actions == ["restart_service:orders-db"]
    assert not toolbox.infra.mitigated


def test_unknown_write_target_is_not_sent_to_gate():
    calls = []

    class Spy:
        def review(self, request):
            calls.append(request)
            return DenyAllGate().review(request)

    from incident_copilot.sandbox import Infra
    from incident_copilot.scenario import load_scenario
    from incident_copilot.tools import Toolbox

    tb = Toolbox(Infra(load_scenario("bad-deploy-checkout")), Spy())
    assert tb.call("rollback_deploy", {"deploy_id": "d-404", "reason": REASON}).is_error
    assert tb.call("toggle_flag", {"flag": "ghost", "enabled": False, "reason": REASON}).is_error
    assert calls == [] and tb.attempted_actions == []


def test_toggle_and_scale_apply_args():
    from incident_copilot.sandbox import Infra
    from incident_copilot.scenario import load_scenario
    from incident_copilot.tools import Toolbox

    infra = Infra(load_scenario("flag-pricing-engine"))
    tb = Toolbox(infra, PolicyGate(["toggle_flag:new_pricing_engine", "scale_service:checkout-api"]))
    tb.call("toggle_flag", {"flag": "new_pricing_engine", "enabled": False, "reason": REASON})
    tb.call("scale_service", {"service": "checkout-api", "replicas": 8, "reason": REASON})
    assert infra.flags["new_pricing_engine"].enabled is False
    assert infra.services["checkout-api"].replicas == 8
    assert "enabled=false" in tb.call("list_flags", {"service": "checkout-api"}).text


def test_interactive_gate_answers():
    printed = []
    req = ActionRequest(tool="restart_service", target="api", args={"service": "api"}, reason=REASON)
    assert InteractiveGate(ask=lambda _: "y", out=printed.append).review(req).approved
    assert not InteractiveGate(ask=lambda _: "", out=printed.append).review(req).approved

    def eof(_):
        raise EOFError

    assert not InteractiveGate(ask=eof, out=printed.append).review(req).approved
    assert any("APPROVAL REQUIRED" in p for p in printed)
