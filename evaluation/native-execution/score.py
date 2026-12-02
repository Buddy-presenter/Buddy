"""Offline scoring of the native PDF/PowerPoint runs from records/ (no provider calls).

Group metrics come from the runner's own pure scoring module
(tests/integration/jev_comparison_metrics.py), so they match the runner's summary.json.
Records are the runner's records.jsonl without the bulky `diagnostics` field.
"""

import importlib.util
import json
from pathlib import Path

RUNS = {
    "three-repeats": "27 Nov 2026, three repeats (published)",
    "rerun": "27 Nov 2026, one repeat (rerun)",
}
GROUPS = ("pdf:direct_current", "pptx:direct_current")
FIELDS = (
    "samples",
    "correct",
    "false_triggers",
    "missed_actions",
    "native_checks",
    "native_completed",
    "provider_or_pipeline_errors",
    "p50_ms",
    "p95_ms",
)


def metrics():
    path = Path(__file__).resolve().parents[2] / "tests/integration/jev_comparison_metrics.py"
    spec = importlib.util.spec_from_file_location("jev_comparison_metrics", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def summarize(here: Path) -> dict:
    summarize_records = metrics().summarize
    meta = json.loads((here / "records" / "runs.json").read_text("utf-8"))
    runs = {}
    for run in RUNS:
        lines = (here / "records" / f"{run}.jsonl").read_text("utf-8").splitlines()
        records = [json.loads(line) for line in lines if line.strip()]
        failed = [
            {
                "case": r["case"],
                "source_format": r["source_format"],
                "category": r["category"],
                "expected_tool": r["expected"]["tool"],
                "chosen_tool": (r.get("target") or {}).get("tool"),
                "decision_correct": r["correct"],
                "error": r["execution"].get("error"),
                "execution_ms": round(r["execution"].get("execution_ms", 0)),
            }
            for r in records
            if "execution" in r and not r["execution"].get("completed")
        ]
        runs[run] = {
            "repeats": meta[run]["repeats"],
            "cases": meta[run]["cases"],
            "corpus_sha256": meta[run]["corpus_sha256"],
            "groups": summarize_records(records),
            "text_groups": summarize_records([r for r in records if r["input_mode"] == "text"]),
            "speech_groups": summarize_records([r for r in records if r["input_mode"] == "speech"]),
            "failed_native_checks": sorted(failed, key=lambda f: (f["source_format"], f["case"])),
        }
    return {"runs": runs}


def render(summary: dict) -> str:
    lines = [
        "| Run | Format | Decisions correct | False triggers | Missed | Errors "
        "| Native checks completed | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for run, title in RUNS.items():
        for group in GROUPS:
            g = summary["runs"][run]["groups"][group]
            lines.append(
                f"| {title} | {group.split(':')[0]} | {g['correct']}/{g['samples']} "
                f"| {g['false_triggers']} | {g['missed_actions']} "
                f"| {g['provider_or_pipeline_errors']} "
                f"| {g['native_completed']}/{g['native_checks']} | {g['p50_ms']} | {g['p95_ms']} |"
            )
    lines += [
        "",
        "**Native checks that did not complete**",
        "",
        "| Run | Case | Format | Category | Expected | Chosen | Decision correct "
        "| Player result | Time in player, ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for run, title in RUNS.items():
        failed = summary["runs"][run]["failed_native_checks"]
        if not failed:
            lines.append(f"| {title} | none | | | | | | | |")
        for f in failed:
            lines.append(
                f"| {title} | {f['case']} | {f['source_format']} | {f['category']} "
                f"| {f['expected_tool']} | {f['chosen_tool']} "
                f"| {'yes' if f['decision_correct'] else 'no'} | `{f['error']}` "
                f"| {f['execution_ms']} |"
            )
    return "\n".join(lines)
