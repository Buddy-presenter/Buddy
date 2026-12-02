"""Offline threshold sweep over records/recording.json (no provider calls).

A recorded row holds Jev's raw choice, its probability and presenting_now. Each setting replays
Buddy's gates: search and panel choices need only the confidence; a slide action also needs
presenting_now at or above the floor. Rows with a provider error are left out.
"""

import json
from pathlib import Path

SETTINGS = (
    (0.60, 0.20, "old (before #254)"),
    (0.50, 0.40, "current (#254)"),
    (0.55, 0.30, "middle"),
    (0.55, 0.20, ""),
    (0.50, 0.30, ""),
    (0.60, 0.30, ""),
    (0.55, 0.40, ""),
    (0.50, 0.20, ""),
)


def expected_matches(expected: str, got: str) -> bool:
    """Same rule as scripts/quality_canary.py expected_matches (tested to agree)."""
    for prefix in ("next_slide@", "previous_slide@", "go_to_slide@"):
        if expected.startswith(prefix):
            expected = "slide@" + expected[len(prefix) :]
    return got == expected


def decide(row, confidence, floor):
    choice = row["choice"]
    if choice.startswith(("search:", "panel:")):
        return choice if row["probability"] >= confidence else "c0"  # not gated by the floor
    if row["presenting"] < floor or choice == "c0" or row["probability"] < confidence:
        return "c0"
    return choice


def score(rows, confidence, floor):
    ok = acted_wrongly = stay = n = 0
    for row in rows:
        if "error" in row:
            continue
        n += 1
        got = decide(row, confidence, floor)
        correct = any(expected_matches(e, got) for e in row.get("accept") or [row["expected"]])
        ok += correct
        if row["expected"] == "c0":
            stay += 1
            acted_wrongly += got != "c0" and not correct
    return {"correct": ok, "n": n, "false_actions": acted_wrongly, "do_nothing_cases": stay}


def summarize(here: Path) -> dict:
    data = json.loads((here / "records" / "recording.json").read_text("utf-8"))
    settings = []
    for confidence, floor, name in SETTINGS:
        sets = {set_name: score(rows, confidence, floor) for set_name, rows in data.items()}
        total = {k: sum(s[k] for s in sets.values()) for k in next(iter(sets.values()))}
        settings.append(
            {
                "confidence": confidence,
                "presenting_floor": floor,
                "name": name,
                "sets": sets,
                "all": {**total, "accuracy": round(total["correct"] / total["n"], 4)},
            }
        )
    return {
        "set_sizes": {k: len(v) for k, v in data.items()},
        "errors": sum("error" in r for rows in data.values() for r in rows),
        "settings": settings,
    }


def render(summary: dict) -> str:
    names = list(summary["set_sizes"])
    lines = [
        "| Setting | " + " | ".join(names) + " | All | False actions (all) |",
        "|---" * (len(names) + 3) + "|",
    ]
    for s in summary["settings"]:
        title = f"{s['confidence']:.2f} / {s['presenting_floor']:.2f}"
        if s["name"]:
            title += f" **{s['name']}**"
        cells = " | ".join(f"{s['sets'][n]['correct']}/{s['sets'][n]['n']}" for n in names)
        a = s["all"]
        lines.append(
            f"| {title} | {cells} | **{a['correct']}/{a['n']} ({a['correct'] / a['n']:.1%})** "
            f"| {a['false_actions']}/{a['do_nothing_cases']} |"
        )
    lines += ["", f"Provider errors in the recording: {summary['errors']}."]
    return "\n".join(lines)
