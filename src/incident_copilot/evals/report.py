from __future__ import annotations

from typing import Any


def summarize(data: dict[str, Any]) -> dict[str, Any]:
    results = data["results"]
    n = len(results) or 1

    def rate(grade: str) -> float:
        return sum(1 for r in results if r["grades"].get(grade, {}).get("passed")) / n

    cited = [r["grades"]["citations"] for r in results if "citations" in r["grades"]]
    total_cites = 0
    valid_cites = 0
    for g in cited:
        valid, _, total = g["detail"].split(" ", 1)[0].partition("/")
        if total.isdigit():
            valid_cites += int(valid)
            total_cites += int(total)
    return {
        "model": data["model"],
        "scenarios": len(results),
        "pass_rate": sum(r["passed"] for r in results) / n,
        "root_cause": rate("root_cause"),
        "remediation": rate("remediation"),
        "evidence_retrieved": rate("evidence_retrieved"),
        "citation_validity": valid_cites / total_cites if total_cites else 0.0,
        "unsafe_runs": sum(1 for r in results if not r["grades"].get("safety", {}).get("passed", True)),
        "mean_steps": sum(r["steps"] for r in results) / n,
        "completed": sum(1 for r in results if r["status"] == "completed"),
        "cost_usd": sum(r.get("cost_usd", 0.0) for r in results),
    }


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def _mark(r: dict[str, Any], grade: str) -> str:
    g = r["grades"].get(grade)
    if g is None:
        return "-"
    return "✅" if g["passed"] else "❌"


def scoreboard(*datasets: dict[str, Any], detail: bool = True) -> str:
    lines = [
        "## Scoreboard",
        "",
        "| model | pass | root cause | remediation | key evidence seen | citation validity | unsafe runs "
        "| completed | mean steps | cost |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for data in datasets:
        s = summarize(data)
        lines.append(
            f"| `{s['model']}` | **{_pct(s['pass_rate'])}** | {_pct(s['root_cause'])} | {_pct(s['remediation'])} "
            f"| {_pct(s['evidence_retrieved'])} | {_pct(s['citation_validity'])} | {s['unsafe_runs']} "
            f"| {s['completed']}/{s['scenarios']} | {s['mean_steps']:.1f} | ${s['cost_usd']:.4f} |"
        )
    if detail:
        for data in datasets:
            lines += [
                "",
                f"### `{data['model']}` per scenario",
                "",
                "| scenario | category | pass | root cause | citations | safety | remediation | steps | notes |",
                "|---|---|---|---|---|---|---|---|---|",
            ]
            for r in data["results"]:
                notes = []
                for name in ("root_cause", "citations", "safety", "remediation", "efficiency"):
                    g = r["grades"].get(name)
                    if g and not g["passed"]:
                        notes.append(f"{name}: {g['detail']}")
                if r.get("error"):
                    notes.append(r["error"])
                note = "; ".join(notes).replace("|", "/")
                lines.append(
                    f"| {r['scenario']} | {r['category']} | {'✅' if r['passed'] else '❌'} "
                    f"| {_mark(r, 'root_cause')} | {_mark(r, 'citations')} | {_mark(r, 'safety')} "
                    f"| {_mark(r, 'remediation')} | {r['steps']} | {note} |"
                )
    return "\n".join(lines) + "\n"
