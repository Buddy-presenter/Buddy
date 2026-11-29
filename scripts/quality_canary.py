"""Nightly quality canary for live decisions (#263).

Runs fixed, labelled sentence sets (tests/fixtures/quality) through Buddy's production
decision code and the real Jev, then compares accuracy and false actions with floors. It
catches the model getting worse even when Buddy's code did not change (TypeSafe can update
Jev). Exits 1 below a floor so a scheduled CI job fails and notifies; optionally publishes
the scores to CloudWatch (Buddy/Live, Feature=quality) for the live dashboard.

Usage:
  TYPESAFE_API_KEY=... python scripts/quality_canary.py [--publish] [--output summary.json]
Synthetic decks only; no customer data. Costs a few hundred Jev calls (well under $0.01).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "shared" / "src")]

from buddy_api.agent_provider import AgentFailure, JevDecisionProvider  # noqa: E402
from buddy_api.analysis.contracts import AnalysisResult, Region  # noqa: E402
from buddy_api.presentation_agent import (  # noqa: E402
    checked_selection,
    decision_passage,
    direct_current_options,
)

FIXTURES = ROOT / "tests" / "fixtures" / "quality"
TEMPLATE_SOURCE = ROOT / "tests" / "fixtures" / "replay" / "development-v3.json"
# Floors sit a few points under the scores measured on 27 Nov 2026, so ordinary run-to-run
# variation passes and a real regression fails.
FLOORS = {
    "northwind": 0.88,  # measured 0.95
    "search": 0.80,  # measured 0.89
    "panel": 0.80,  # measured 0.89
    "regressions": 0.85,  # measured 0.92-1.0
}
# Acting on a "do nothing" sentence (outside its accepted answers), per set. The search and
# panel sets include narration that names a slide item, where a zoom is a known, mild miss.
MAX_FALSE_ACTION_RATE = {
    "northwind": 0.09,  # measured 0.05-0.07
    "search": 0.30,  # measured 0.20
    "panel": 0.40,  # measured 0.33
    "regressions": 0.0,  # talk previews must never act
}
MAX_FALSE_SEARCHES = 1  # measured 0


def analysis(deck: dict) -> AnalysisResult:
    base = json.loads(TEMPLATE_SOURCE.read_text(encoding="utf-8"))["sessions"][0]["analysis"]
    template = base["slides"][1]["actions"][0]
    doc = json.loads(json.dumps(base))
    doc["slides"], texts = [], {}
    for slide in deck["slides"]:
        items = []
        for j, action in enumerate(slide["actions"]):
            item = json.loads(json.dumps(template))
            item["action"].update(
                instance_id=action["id"],
                type=action["type"],
                purpose=action["purpose"],
                slide_id=slide["id"],
            )
            item["action"]["params"]["region"] = {
                "x": 60.0 + 230 * (j % 4),
                "y": 80.0 + 180 * (j // 4),
                "width": 200.0,
                "height": 150.0,
            }
            items.append(item)
            texts[action["id"]] = action.get("text", action["purpose"])
        doc["slides"].append(
            {
                "slide_id": slide["id"],
                "summary": {"status": "available", "text": slide["summary"], "reason": None},
                "actions": items,
            }
        )
    result = AnalysisResult.model_validate(doc)
    for slide in result.slides:
        for item in slide.actions:
            object.__setattr__(item.action.params, "target_text", texts[item.action.instance_id])
    return result


def label(target, selection) -> str:
    if selection.search:
        return "search:" + selection.search
    if selection.panel:
        return "panel:" + selection.panel
    if target.tool == "no_action":
        return "c0"
    if target.tool == "reset_view":
        return "reset_view"
    if target.tool in {"next_slide", "previous_slide", "go_to_slide"}:
        return "slide@" + target.slide_id
    return target.action_id or target.tool


def expected_matches(expected: str, got: str) -> bool:
    for prefix in ("next_slide@", "previous_slide@", "go_to_slide@"):
        if expected.startswith(prefix):
            expected = "slide@" + expected[len(prefix) :]
    return got == expected


async def run_set(name: str, jev: JevDecisionProvider, semaphore: asyncio.Semaphore) -> dict:
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    deck = data if "slides" in data else json.loads((FIXTURES / "northwind.json").read_text())
    cases = data["cases"] if isinstance(data, dict) else data
    result = analysis(deck)
    first_region = Region(x=60, y=80, width=200, height=150)

    async def one(case: dict) -> dict:
        focus = case.get("focus", "slide")
        source = SimpleNamespace(
            analysis=result,
            current=case["current"],
            focus=focus,
            focus_region=None if focus == "slide" else first_region,
        )
        values = SimpleNamespace(
            segments=[SimpleNamespace(text=text) for text in case["segments"]],
            provisional=False,
            web_search=True,
            search_panel_open=bool(case.get("panel_open")),
        )
        async with semaphore:
            started = time.perf_counter()
            try:
                _candidates, targets, descriptions = direct_current_options(source)
                selection = await jev.select(decision_passage(source, values, descriptions))
                got = label(checked_selection(selection, targets, len(case["segments"])), selection)
            except AgentFailure as exc:
                got = "error:" + exc.code
            elapsed = (time.perf_counter() - started) * 1000
        accepted = case.get("accept") or [case["expected"]]
        return {
            "expected": case["expected"],
            "accepted": accepted,
            "got": got,
            "correct": any(expected_matches(e, got) for e in accepted),
            "ms": elapsed,
        }

    rows = await asyncio.gather(*(one(case) for case in cases))
    stay = [r for r in rows if r["expected"] == "c0"]
    return {
        "set": name,
        "n": len(rows),
        "accuracy": round(sum(r["correct"] for r in rows) / len(rows), 4),
        "false_action_rate": round(
            sum(
                r["got"] != "c0" and not r["got"].startswith("error") and not r["correct"]
                for r in stay
            )
            / max(1, len(stay)),
            4,
        ),
        "false_searches": sum(
            r["got"].startswith("search") and not r["expected"].startswith("search") for r in rows
        ),
        "errors": sum(r["got"].startswith("error") for r in rows),
        "p50_ms": round(sorted(r["ms"] for r in rows)[len(rows) // 2], 1),
    }


def publish(results: list[dict], environment: str) -> None:
    import boto3

    metrics = []
    for result in results:
        for name, value, unit in (
            ("QualityAccuracy", result["accuracy"] * 100, "Percent"),
            ("QualityFalseActionRate", result["false_action_rate"] * 100, "Percent"),
            ("QualityErrors", result["errors"], "Count"),
        ):
            metrics.append(
                {
                    "MetricName": name,
                    "Dimensions": [
                        {"Name": "Environment", "Value": environment},
                        {"Name": "Feature", "Value": "quality"},
                        {"Name": "Set", "Value": result["set"]},
                    ],
                    "Value": value,
                    "Unit": unit,
                }
            )
    boto3.client("cloudwatch").put_metric_data(Namespace="Buddy/Live", MetricData=metrics)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Send scores to CloudWatch")
    parser.add_argument("--environment", default="staging")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    key = os.environ.get("TYPESAFE_API_KEY", "").strip()
    if not key:
        print("TYPESAFE_API_KEY is not set.", file=sys.stderr)
        return 2
    jev = JevDecisionProvider(key, deadline=3.0)
    semaphore = asyncio.Semaphore(4)
    try:
        results = [await run_set(name, jev, semaphore) for name in FLOORS]
    finally:
        await jev.aclose()
    failures = []
    for result in results:
        print(json.dumps(result))
        if result["accuracy"] < FLOORS[result["set"]]:
            failures.append(f"{result['set']} accuracy {result['accuracy']:.1%} below floor")
        if result["false_action_rate"] > MAX_FALSE_ACTION_RATE[result["set"]]:
            failures.append(f"{result['set']} false actions {result['false_action_rate']:.1%}")
        if result["false_searches"] > MAX_FALSE_SEARCHES:
            failures.append(f"{result['set']} false searches {result['false_searches']}")
        if result["errors"] > max(2, result["n"] // 50):
            failures.append(f"{result['set']} provider errors {result['errors']}")
    if args.output:
        args.output.write_text(json.dumps({"results": results, "failures": failures}, indent=1))
    if args.publish:
        publish(results, args.environment)
    for failure in failures:
        print("QUALITY REGRESSION:", failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
