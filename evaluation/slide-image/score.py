"""Offline scoring of the slide-image study from records/ (no provider calls).

Percentiles use the recorded run's own rule: sorted[n // 2] and sorted[int(n * 0.95)].
Input tokens per call were printed as medians only (records/run.log); no per-case count exists.
"""

import json
import re
from pathlib import Path

SETS = ("vision", "deck10", "deck40")
CONDITIONS = ("full", "full+image", "thin", "thin+image")
ITEMS = {"named_item", "stated_value"}


def group(rows):
    ms = sorted(r["ms"] for r in rows)
    stay = [r for r in rows if r["expected"] == "c0"]
    return {
        "n": len(rows),
        "correct": sum(r["correct"] for r in rows),
        "false_actions_on_do_nothing": sum(
            r["got"] != "c0" and not r["got"].startswith("error") for r in stay
        ),
        "do_nothing_cases": len(stay),
        "errors": sum(r["got"].startswith("error") for r in rows),
        "p50_ms": round(ms[len(ms) // 2]),
        "p95_ms": round(ms[int(len(ms) * 0.95)]),
    }


def summarize(here: Path) -> dict:
    rows = {
        s: json.loads((here / "records" / f"results-{s}.json").read_text("utf-8")) for s in SETS
    }
    sets = {
        s: {c: group([r for r in rows[s] if r["condition"] == c]) for c in CONDITIONS} for s in SETS
    }
    decks = rows["deck10"] + rows["deck40"]
    subsets = {
        "deck10 + deck40": lambda r: True,
        "context sentences": lambda r: r["category"].startswith("context_"),
        "item sentences (named item or stated value)": lambda r: r["category"] in ITEMS,
    }
    combined = {
        name: {c: group([r for r in decks if r["condition"] == c and keep(r)]) for c in CONDITIONS}
        for name, keep in subsets.items()
    }
    log = (here / "records" / "run.log").read_text("utf-8")
    tokens = {
        ("with_image" if m.group(1) == "with" else "without_image"): int(m.group(2))
        for m in re.finditer(r"input tokens per call (with|without) image: median (\d+)", log)
    }
    return {"sets": sets, "combined": combined, "median_input_tokens_from_run_log": tokens}


def render(summary: dict) -> str:
    head = "| Set | " + " | ".join(CONDITIONS) + " |"
    lines = [head, "|---" * (len(CONDITIONS) + 1) + "|"]
    for name, by in summary["sets"].items():
        lines.append(
            f"| {name} | "
            + " | ".join(f"{by[c]['correct']}/{by[c]['n']}" for c in CONDITIONS)
            + " |"
        )
    for name, by in summary["combined"].items():
        lines.append(
            f"| {name} | "
            + " | ".join(f"{by[c]['correct']}/{by[c]['n']}" for c in CONDITIONS)
            + " |"
        )
    false = " | ".join(
        str(sum(summary["sets"][s][c]["false_actions_on_do_nothing"] for s in SETS))
        for c in CONDITIONS
    )
    errors = " | ".join(str(sum(summary["sets"][s][c]["errors"] for s in SETS)) for c in CONDITIONS)
    lines += [f"| False actions on do-nothing sentences | {false} |", f"| Errors | {errors} |"]
    lines += ["", "| Set | Condition | p50 ms | p95 ms |", "|---|---|---|---|"]
    for name, by in summary["sets"].items():
        for c in CONDITIONS:
            lines.append(f"| {name} | {c} | {by[c]['p50_ms']} | {by[c]['p95_ms']} |")
    tokens = summary["median_input_tokens_from_run_log"]
    lines += [
        "",
        f"Median input tokens per call (console log only): {tokens['without_image']} without "
        f"the image, {tokens['with_image']} with it.",
    ]
    return "\n".join(lines)
