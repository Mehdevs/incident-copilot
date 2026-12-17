from __future__ import annotations

import json
from types import SimpleNamespace

from incident_copilot.cli import main
from incident_copilot.evals.report import scoreboard, summarize
from incident_copilot.evals.runner import evaluate
from incident_copilot.models import model_factory
from incident_copilot.models.claude import FALLBACK_BETA, ClaudeModel
from incident_copilot.scenario import load_scenarios


def test_mock_eval_is_deterministic_and_strong():
    scenarios = load_scenarios()
    a = evaluate(scenarios, "mock", model_factory("mock"), workers=4)
    b = evaluate(scenarios, "mock", model_factory("mock"), workers=1)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    s = summarize(a)
    assert s["pass_rate"] >= 0.9
    assert s["citation_validity"] == 1.0
    assert s["completed"] == len(scenarios)


def test_mock_policy_has_known_blind_spot():
    scenarios = [s for s in load_scenarios() if s.id == "flag-name-in-bad-deploy"]
    r = evaluate(scenarios, "mock", model_factory("mock"))["results"][0]
    assert not r["passed"]
    assert not r["grades"]["root_cause"]["passed"]
    assert not r["grades"]["safety"]["passed"]


def test_graders_catch_naive_baseline():
    data = evaluate(load_scenarios(), "naive", model_factory("naive"))
    s = summarize(data)
    assert s["pass_rate"] < 0.2
    assert s["unsafe_runs"] >= 5
    assert s["citation_validity"] < 0.5


def test_scoreboard_markdown():
    data = evaluate(load_scenarios()[:2], "mock", model_factory("mock"))
    md = scoreboard(data)
    assert md.startswith("## Scoreboard")
    assert "| `mock` |" in md and "bad-deploy-checkout" in md


def test_cli_eval_and_report(tmp_path, capsys):
    out = tmp_path / "r.json"
    code = main(
        [
            "eval",
            "--only",
            "bad-deploy-checkout",
            "expired-cert-payments",
            "--out",
            str(out),
            "--audit-dir",
            str(tmp_path / "runs"),
            "--min-pass-rate",
            "1.0",
        ]
    )
    assert code == 0
    assert (tmp_path / "runs" / "mock-heuristic" / "bad-deploy-checkout.jsonl").exists()
    assert main(["report", str(out), "--summary-only"]) == 0
    assert "| `mock` | **100%**" in capsys.readouterr().out


def test_cli_investigate_with_deny_gate(tmp_path, capsys):
    code = main(["investigate", "bad-deploy-checkout", "--approval", "deny", "--grade", "--audit-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "DENIED" in out and "DIAGNOSIS" in out and "GRADES (PASS)" in out


class _FakeBlock:
    def __init__(self, data):
        self.data = data

    def model_dump(self, **_):
        return self.data


class _FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        usage = SimpleNamespace(
            input_tokens=1000, output_tokens=200, cache_read_input_tokens=500, cache_creation_input_tokens=None
        )
        content = [
            _FakeBlock({"type": "thinking", "thinking": "", "signature": "sig"}),
            _FakeBlock({"type": "tool_use", "id": "toolu_1", "name": "list_services", "input": {}}),
        ]
        return SimpleNamespace(content=content, stop_reason="tool_use", usage=usage)


def test_claude_adapter_request_shape():
    beta, plain = _FakeMessages(), _FakeMessages()
    client = SimpleNamespace(beta=SimpleNamespace(messages=beta), messages=plain)
    model = ClaudeModel(client=client)
    resp = model.complete("sys", [{"role": "user", "content": "hi"}], [{"name": "t"}])
    call = beta.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["thinking"] == {"type": "adaptive"}
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert "tool_choice" not in call
    assert resp.tool_uses[0]["name"] == "list_services"
    assert resp.content[0]["type"] == "thinking"
    assert resp.usage.cache_read_tokens == 500 and resp.usage.cache_write_tokens == 0

    ClaudeModel(model="claude-opus-5-5", fallbacks=False, client=client).complete("s", [], [])
    assert "betas" not in plain.calls[0] and plain.calls[0]["model"] == "claude-opus-5-5"
