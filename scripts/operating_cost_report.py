"""Summarize operating-cost runs: time to a visible slide action and Jev cost per success.

Reads the records written by ``tests/integration/measure_operating_cost.py``: one folder
per run with ``run.json``, ``lines.jsonl``, ``calls.jsonl`` and ``desktop.log``. It makes
no network calls. Output is deterministic, so ``--check`` verifies that the committed
summary and results table still match their records.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from runpy import run_path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs" / "operating-cost"
_LATENCY = run_path(str(Path(__file__).resolve().parent / "presentation_latency_report.py"))
latency_report = _LATENCY["build_report"]
percentiles = _LATENCY["_percentiles"]  # Nearest-rank p50/p95, the same rule as the report.

# Jev 1.14 list price, read on 2026-12-02 from the provider's model table. Input tokens are
# billed; output tokens are free. Update the date and source together with the numbers.
PRICE = {
    "model": "jev-1.14.0",
    "usd_per_million_input_tokens": 0.042,
    "usd_per_million_output_tokens": 0.0,
    "checked": "2026-12-02",
    "source": "https://docs.typesafe.ai/models",
}
KINDS = {
    "navigate": "navigate",
    "zoom_region": "zoom",
    "highlight_region": "highlight",
    "reset_view": "reset",
}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines() if row]


def _spread(values: list[int]) -> dict[str, int | None]:
    result: dict[str, int | None] = percentiles(values)
    return result


def _usd(value: float) -> float:
    return round(value, 8)


def summarize_run(folder: Path) -> dict[str, Any]:
    """One run (one source format under one set of conditions)."""
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    lines = _read_jsonl(folder / "lines.jsonl")
    calls = _read_jsonl(folder / "calls.jsonl")
    source_format = run["format"]
    spoken = [line for line in lines if line["result"] != "skipped_no_focus"]
    commands = [line for line in spoken if line["expect"] != "no_action"]
    successes = [line for line in commands if line["result"] == "correct"]

    # Latency of the successful actions: the action each successful line asked for.
    def success_values(field: str, *, route: str | None = None, kind: str | None = None):
        return [
            line["success"][field]
            for line in successes
            if (route is None or line["success"]["route"] == route)
            and (kind is None or KINDS[line["expect"]] == kind)
        ]

    latency = {
        "capture_to_visible": _spread(success_values("capture_to_action_ms")),
        "last_word_to_visible": _spread(success_values("last_word_to_action_ms")),
        "by_route": {
            route: {
                "capture_to_visible": _spread(success_values("capture_to_action_ms", route=route)),
                "last_word_to_visible": _spread(
                    success_values("last_word_to_action_ms", route=route)
                ),
            }
            for route in ("local", "server")
        },
        "by_kind": {
            kind: _spread(success_values("capture_to_action_ms", kind=kind))
            for kind in KINDS.values()
        },
        # Every completed action in the desktop log, correct or not (the latency report's view).
        "all_completed_actions": latency_report([folder / "desktop.log"])["actions"].get(
            source_format, {"sample_count": 0, "p50_ms": None, "p95_ms": None, "outcomes": {}}
        ),
    }

    jev = [call for row in calls for call in row["jev"]]
    measured = [call["input_tokens"] for call in jev if call["input_tokens"] is not None]
    unmeasured = len(jev) - len(measured)
    mean_tokens = round(sum(measured) / len(measured)) if measured else 0
    input_tokens = sum(measured) + unmeasured * mean_tokens
    output_tokens = sum(call["output_tokens"] or 0 for call in jev)
    cost = (
        input_tokens * PRICE["usd_per_million_input_tokens"]
        + output_tokens * PRICE["usd_per_million_output_tokens"]
    ) / 1_000_000

    def answer(row: dict[str, Any]) -> str:
        decision = row["decision"]
        if decision is None:
            return f"http_{row['status']}"
        if decision["tool"] != "no_action" or decision["search"] or decision["panel"]:
            return "action"
        return str(decision["reason"])

    speech_seconds = sum(line["speech_ms"] for line in spoken) / 1000
    count = len(successes)
    return {
        "format": source_format,
        "partial_growth_chars": run["desktop"]["partial_growth_chars"],
        "started_utc": run["started_utc"],
        "lines": {
            "scripted": len(lines),
            "spoken": len(spoken),
            "commands": len(commands),
            "narration": len(spoken) - len(commands),
            "corrected_before": sum(1 for line in spoken if line["corrected_before"]),
            "results": dict(sorted(Counter(line["result"] for line in lines).items())),
        },
        "successful_actions": count,
        "successful_by_route": dict(
            sorted(Counter(line["success"]["route"] for line in successes).items())
        ),
        "latency_ms": latency,
        "decisions": {
            "requests": len(calls),
            "answers": dict(sorted(Counter(answer(row) for row in calls).items())),
            "server_elapsed": _spread(
                [row["decision"]["elapsed_ms"] for row in calls if row["decision"] is not None]
            ),
        },
        "jev": {
            "calls": len(jev),
            "calls_with_reported_usage": len(measured),
            "calls_with_slide_image": sum(1 for call in jev if call["image"]),
            "input_tokens": {
                "total": input_tokens,
                "estimated_for_calls_without_usage": unmeasured * mean_tokens,
                "mean_per_call": mean_tokens,
                "p50_per_call": percentiles(measured)["p50_ms"],
                "p95_per_call": percentiles(measured)["p95_ms"],
            },
            "output_tokens_total": output_tokens,
            "provider_round_trip": _spread(
                [call["provider_ms"] for call in jev if call["provider_ms"] is not None]
            ),
        },
        "cost_usd": {
            "total": _usd(cost),
            "per_successful_action": _usd(cost / count) if count else None,
            "per_1000_successful_actions": round(1000 * cost / count, 4) if count else None,
            "per_hour_of_speech": round(cost * 3600 / speech_seconds, 4)
            if speech_seconds
            else None,
        },
        "per_successful_action": {
            "decision_requests": round(len(calls) / count, 2) if count else None,
            "jev_calls": round(len(jev) / count, 2) if count else None,
        },
        "speech_seconds": round(speech_seconds, 1),
        "jev_calls_per_speech_minute": round(len(jev) * 60 / speech_seconds, 1)
        if speech_seconds
        else None,
    }


def build_summary(runs: Path) -> dict[str, Any]:
    folders = sorted(path.parent for path in runs.glob("*/run.json"))
    return {
        "schema": "buddy.operating-cost-summary.v1",
        "price": PRICE,
        "runs": {folder.name: summarize_run(folder) for folder in folders},
    }


def _ms(value: int | None) -> str:
    return "–" if value is None else f"{value / 1000:.2f} s"


def markdown(summary: dict[str, Any]) -> str:
    """The results tables quoted by docs/operating-cost.md."""
    runs = summary["runs"]
    price = summary["price"]
    out = [
        "# Operating cost results",
        "",
        "Generated by `python scripts/operating_cost_report.py` from the records in",
        "[runs/](runs/). Do not edit by hand. Conditions and method:",
        "[operating cost](../operating-cost.md).",
        "",
        "## Time to a visible action (successful actions)",
        "",
        "| Run | Format | Checks unfinished speech every | Successful actions | "
        "Capture → visible p50 / p95 | Last word → visible p50 / p95 |",
        "|---|---|---|---|---|---|",
    ]
    for name, run in runs.items():
        latency = run["latency_ms"]
        capture, last = latency["capture_to_visible"], latency["last_word_to_visible"]
        out.append(
            f"| {name} | {run['format'].upper()} | {run['partial_growth_chars']} characters | "
            f"{run['successful_actions']} | {_ms(capture['p50_ms'])} / {_ms(capture['p95_ms'])}"
            f" | {_ms(last['p50_ms'])} / {_ms(last['p95_ms'])} |"
        )
    out += [
        "",
        "### By route and kind (capture → visible, p50 / p95)",
        "",
        "| Run | Local command | Jev decision | Navigate | Zoom | Highlight | Reset |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, run in runs.items():
        latency = run["latency_ms"]

        def cell(value: dict[str, Any]) -> str:
            if not value["sample_count"]:
                return "–"
            return f"{_ms(value['p50_ms'])} / {_ms(value['p95_ms'])} (n={value['sample_count']})"

        routes = [cell(latency["by_route"][r]["capture_to_visible"]) for r in ("local", "server")]
        kinds = [cell(latency["by_kind"][k]) for k in ("navigate", "zoom", "highlight", "reset")]
        out.append(f"| {name} | " + " | ".join(routes + kinds) + " |")
    out += [
        "",
        "## Cost per successful action",
        "",
        f"Jev price: ${price['usd_per_million_input_tokens']} per million input tokens, "
        f"output free ({price['model']}, checked {price['checked']}, {price['source']}).",
        "",
        "| Run | Decision requests | Jev calls | Input tokens per call (mean / p95) | "
        "Total cost | Per successful action | Per 1,000 actions | Per hour of speech |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, run in runs.items():
        jev, cost = run["jev"], run["cost_usd"]
        tokens = jev["input_tokens"]
        per_action = cost["per_successful_action"]
        out.append(
            f"| {name} | {run['decisions']['requests']} | {jev['calls']} | "
            f"{tokens['mean_per_call']:,} / {tokens['p95_per_call'] or 0:,} | "
            f"${cost['total']:.6f} | "
            + ("–" if per_action is None else f"${per_action:.6f}")
            + f" | ${cost['per_1000_successful_actions']} | ${cost['per_hour_of_speech']} |"
        )
    out += [
        "",
        "## Reliability",
        "",
        "| Run | Commands spoken | Correct | Wrong | Missed | Narration acted on | "
        "Skipped (nothing to reset) | Corrected by hand first |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, run in runs.items():
        results = run["lines"]["results"]
        out.append(
            f"| {name} | {run['lines']['commands']} | {results.get('correct', 0)} | "
            f"{results.get('wrong', 0)} | {results.get('missed', 0)} | "
            f"{results.get('false_action', 0)} of {run['lines']['narration']} | "
            f"{results.get('skipped_no_focus', 0)} | {run['lines']['corrected_before']} |"
        )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=RESULTS / "runs")
    parser.add_argument("--summary", type=Path, default=RESULTS / "summary.json")
    parser.add_argument("--markdown", type=Path, default=RESULTS / "results.md")
    parser.add_argument(
        "--check", action="store_true", help="Fail if the committed outputs are out of date"
    )
    args = parser.parse_args(argv)
    if not args.runs.is_dir():
        parser.error(f"Run folder does not exist: {args.runs}")
    summary = build_summary(args.runs)
    outputs = {
        args.summary: json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        args.markdown: markdown(summary),
    }
    if args.check:
        stale = [
            str(path)
            for path, text in outputs.items()
            if not path.is_file() or path.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("Out of date; regenerate with scripts/operating_cost_report.py:", *stale)
            return 1
        return 0
    for path, text in outputs.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps({name: run["cost_usd"] for name, run in summary["runs"].items()}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
