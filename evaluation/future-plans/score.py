"""Offline scoring of a probe study from records/ (no provider calls).

Used by future-plans and reset-requests. Every sentence in inputs/deck.json has the same
intended outcome (`expected`); a row counts when Buddy's final result equals it.
"""

import json
from collections import Counter
from pathlib import Path

RUNS = {
    "results": "Before #258 (main at the time)",
    "results-after-fix": "#258, first run",
    "results-after-fix-b": "#258, second run",
    "results-ctx1": "#262, earlier sentences carry the topic",
}


def summarize(here: Path) -> dict:
    expected = json.loads((here / "inputs" / "deck.json").read_text("utf-8"))["expected"]
    runs = {}
    for name, title in RUNS.items():
        rows = json.loads((here / "records" / f"{name}.json").read_text("utf-8"))
        runs[name] = {
            "title": title,
            "n": len(rows),
            "intended": sum(r["result"] == expected for r in rows),
            "jev_top_choice_intended": sum(r["jev_top_choice"] == expected for r in rows),
            "presenting_now_at_least_0_4": sum(r["presenting_now"] >= 0.4 for r in rows),
            "results": dict(sorted(Counter(r["result"] for r in rows).items())),
        }
    return {"expected": expected, "runs": runs}


def render(summary: dict) -> str:
    lines = [
        f"Intended outcome for every sentence: `{summary['expected']}`.",
        "",
        "| Run | Intended result | Jev's top choice intended | presenting_now >= 0.4 "
        "| All results |",
        "|---|---|---|---|---|",
    ]
    for run in summary["runs"].values():
        results = ", ".join(f"{k} {v}" for k, v in run["results"].items())
        lines.append(
            f"| {run['title']} | {run['intended']}/{run['n']} "
            f"| {run['jev_top_choice_intended']}/{run['n']} "
            f"| {run['presenting_now_at_least_0_4']}/{run['n']} | {results} |"
        )
    return "\n".join(lines)
