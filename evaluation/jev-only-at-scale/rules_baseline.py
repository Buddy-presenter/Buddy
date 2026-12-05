"""Compare current explicit navigation rules with archived Jev choices on identical rows."""

import json
import runpy
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
navigation_intent = runpy.run_path(str(ROOT / "frontend/src/buddy_desktop/navigation.py"))[
    "navigation_intent"
]


def rules_choice(current: str, latest: str, slide_ids: list[str]) -> str:
    """Recognize an explicit move or abstain, without inferring presentation topics."""
    intent = navigation_intent(latest)
    if intent is None:
        return "c0"
    kind, amount = intent
    position = slide_ids.index(current)
    if kind == "relative":
        destination = position + amount
    elif kind == "absolute":
        destination = amount - 1
    elif kind == "last":
        destination = len(slide_ids) - 1
    elif kind == "middle":
        destination = (len(slide_ids) - 1) // 2
    else:
        raise ValueError(f"Unexpected navigation intent: {kind}")
    if 0 <= destination < len(slide_ids) and destination != position:
        return f"slide@{slide_ids[destination]}"
    return "c0"


def outcome(choice: str, expected: str) -> str:
    if choice == expected:
        return "correct"
    if choice.startswith("error"):
        return "provider_error"
    if expected == "c0":
        return "false_action"
    return "missed_action" if choice == "c0" else "wrong_action"


def compare() -> dict:
    summary = {}
    for deck in ("deck10", "deck40", "deck120", "northwind"):
        data = json.loads((HERE / "records" / f"results-{deck}.json").read_text(encoding="utf-8"))
        source = (
            ROOT / "tests/fixtures/quality/northwind.json"
            if deck == "northwind"
            else HERE / "inputs" / f"{deck}.json"
        )
        slide_ids = [
            slide["id"] for slide in json.loads(source.read_text(encoding="utf-8"))["slides"]
        ]
        assert len(slide_ids) == data["slides"]
        rules, archived, paired = Counter(), Counter(), Counter()
        for row in data["rows"]:
            if row["mode"] != "direct":
                continue
            expected = row["expected"]
            simple = outcome(rules_choice(row["current"], row["segments"][-1], slide_ids), expected)
            decision = outcome(row["got"], expected)
            rules[simple] += 1
            archived[decision] += 1
            paired[f"rules_{simple == 'correct'}_archive_{decision == 'correct'}"] += 1
        summary[deck] = {
            "rules": dict(rules),
            "archived_jev": dict(archived),
            "paired": dict(paired),
        }
    return summary


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2, sort_keys=True))
