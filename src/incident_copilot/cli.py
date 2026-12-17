from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path

from .agent import AgentRun, Limits
from .approval import DenyAllGate, InteractiveGate, PolicyGate
from .evals.graders import grade_run
from .evals.report import scoreboard
from .evals.runner import evaluate, load_results, run_scenario, save_results
from .models import model_factory
from .scenario import load_scenario, load_scenarios


def _limits(args: argparse.Namespace) -> Limits:
    return Limits(max_steps=args.max_steps, max_total_tokens=args.max_tokens, max_cost_usd=args.max_cost)


def render_transcript(run: AgentRun, max_lines: int = 6) -> str:
    out: list[str] = []
    for rec in run.tool_calls:
        args = ", ".join(f"{k}={v!r}" for k, v in rec.args.items()) if rec.name != "submit_diagnosis" else "..."
        out.append(f"step {rec.step:>2} > {rec.name}({args})")
        if rec.name == "submit_diagnosis":
            out.append(f"         {rec.output}")
            continue
        lines = rec.output.splitlines()
        shown = lines[:max_lines] + ([f"... ({len(lines) - max_lines} more lines)"] if len(lines) > max_lines else [])
        out += [f"         {ln}" for ln in shown]
    d = run.diagnosis
    out.append("")
    out.append(
        f"status: {run.status} ({run.stop_detail}); steps={run.steps} tokens={run.usage.total} cost=${run.cost_usd:.4f}"
    )
    if d:
        out += [
            "",
            "DIAGNOSIS",
            f"  root cause : {d.root_cause_category} in {d.root_cause_service}"
            + (f" (trigger {d.trigger})" if d.trigger else ""),
            f"  confidence : {d.confidence:.2f}",
            "  summary    : " + textwrap.fill(d.summary, 96, subsequent_indent=" " * 15),
            f"  remediation: {d.remediation_key} - {d.remediation.details}",
            "  evidence   :",
        ]
        out += [f"    [{c.evidence_id}] {c.quote}" for c in d.evidence]
    return "\n".join(out)


def cmd_list(args: argparse.Namespace) -> int:
    for s in load_scenarios(args.scenarios):
        print(f"{s.id:<40} {s.expected.category:<26} {s.title}")
    return 0


def cmd_investigate(args: argparse.Namespace) -> int:
    scenario = load_scenario(args.scenario)
    gate = {"interactive": InteractiveGate(), "deny": DenyAllGate(), "policy": PolicyGate(scenario.allowed_actions)}[
        args.approval
    ]
    factory = model_factory(args.model, effort=args.effort, fallbacks=not args.no_fallbacks)
    limits = _limits(args)
    print(f"# {scenario.title}\nALERT on {scenario.alert.service}: {scenario.alert.summary}\n")
    run, _ = run_scenario(scenario, factory, limits, args.audit_dir, gate=gate)
    print(render_transcript(run))
    if args.grade:
        graded = grade_run(run, scenario, limits)
        print("\nGRADES (" + ("PASS" if graded["passed"] else "FAIL") + ")")
        for g in graded["grades"].values():
            print(f"  {'ok  ' if g['passed'] else 'FAIL'} {g['name']:<19} {g['detail']}")
    return 0 if run.status == "completed" else 1


def cmd_eval(args: argparse.Namespace) -> int:
    scenarios = load_scenarios(args.scenarios)
    if args.only:
        scenarios = [s for s in scenarios if s.id in set(args.only)]
    factory = model_factory(args.model, effort=args.effort, fallbacks=not args.no_fallbacks)
    data = evaluate(scenarios, args.model, factory, _limits(args), args.audit_dir, args.workers)
    save_results(data, args.out)
    print(scoreboard(data, detail=not args.summary_only))
    print(f"results written to {args.out}")
    if args.min_pass_rate is not None:
        rate = sum(r["passed"] for r in data["results"]) / max(1, len(data["results"]))
        if rate < args.min_pass_rate:
            print(f"pass rate {rate:.2%} below threshold {args.min_pass_rate:.2%}", file=sys.stderr)
            return 1
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    datasets = [load_results(p) for p in args.results]
    text = scoreboard(*datasets, detail=not args.summary_only)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="incident-copilot", description="SRE incident investigation agent")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--model", default="mock", help="mock | naive | claude-sonnet-5-5 | any claude-* id")
        sp.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
        sp.add_argument("--no-fallbacks", action="store_true", help="disable server-side refusal fallbacks")
        sp.add_argument("--max-steps", type=int, default=20)
        sp.add_argument("--max-tokens", type=int, default=400_000, help="total token budget per run")
        sp.add_argument("--max-cost", type=float, default=2.0, help="USD budget per run")
        sp.add_argument("--audit-dir", default="runs", help="directory for JSONL audit logs")

    sp = sub.add_parser("list", help="list bundled scenarios")
    sp.add_argument("--scenarios", default=None)
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("investigate", help="run the agent on one scenario")
    sp.add_argument("scenario", help="scenario id or path to a YAML file")
    sp.add_argument("--approval", default="interactive", choices=["interactive", "deny", "policy"])
    sp.add_argument("--grade", action="store_true", help="grade the run against the scenario answer key")
    common(sp)
    sp.set_defaults(func=cmd_investigate)

    sp = sub.add_parser("eval", help="run the evaluation suite")
    sp.add_argument("--scenarios", default=None)
    sp.add_argument("--only", nargs="*", help="scenario ids to run")
    sp.add_argument("--out", default="results/mock.json")
    sp.add_argument("--workers", type=int, default=4)
    sp.add_argument("--summary-only", action="store_true")
    sp.add_argument("--min-pass-rate", type=float, default=None, help="exit non-zero below this pass rate (0-1)")
    common(sp)
    sp.set_defaults(func=cmd_eval)

    sp = sub.add_parser("report", help="print a markdown scoreboard from one or more results files")
    sp.add_argument("results", nargs="+")
    sp.add_argument("--out", default=None)
    sp.add_argument("--summary-only", action="store_true")
    sp.set_defaults(func=cmd_report)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
