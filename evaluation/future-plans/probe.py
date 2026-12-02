"""Ask the real Jev a few sentences on a small synthetic deck, with production inputs.

Used by the future-plans and reset-requests studies. The input JSON holds the deck slides, the
sentences, and `asked_from`: the slides (and the zoom/highlight view on each) the sentences are
asked from. Every sentence uses Buddy's production decision passage, options and thresholds.

Usage (real Jev calls, one per sentence and slide):
  TYPESAFE_API_KEY=... python evaluation/future-plans/probe.py <input.json> <output.json>
e.g. evaluation/reset-requests/inputs/deck.json evaluation/reset-requests/records/new.json
"""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "shared" / "src")]
spec = importlib.util.spec_from_file_location("canary", ROOT / "scripts" / "quality_canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)
import buddy_api.agent_provider as ap  # noqa: E402


def name(target):
    if target.tool in {"next_slide", "previous_slide", "go_to_slide"}:
        return "slide@" + target.slide_id
    return target.action_id or target.tool


async def main(deck_path: Path, out: Path):
    deck = json.loads(deck_path.read_text(encoding="utf-8"))
    result = canary.analysis(deck)
    region = canary.Region(x=60, y=80, width=200, height=150)
    jev = ap.JevDecisionProvider(os.environ["TYPESAFE_API_KEY"])
    rows = []
    try:
        for current, focus in deck["asked_from"].items():
            source = SimpleNamespace(
                analysis=result,
                current=current,
                focus=focus,
                focus_region=None if focus == "slide" else region,
            )
            _c, targets, descriptions = canary.direct_current_options(source)
            names = {f"c{i}": name(t) for i, t in enumerate(targets)}
            for text in deck["sentences"]:
                values = SimpleNamespace(
                    segments=[SimpleNamespace(text=text)], provisional=False, web_search=True
                )
                trace: dict = {}
                token = ap.DECISION_TRACE.set(trace)
                try:
                    selection = await jev.select(
                        canary.decision_passage(source, values, descriptions)
                    )
                finally:
                    ap.DECISION_TRACE.reset(token)
                response = trace["provider_response"]
                top = sorted(response["action_probabilities"].items(), key=lambda kv: -kv[1])[:2]
                rows.append(
                    {
                        "current": current,
                        "sentence": text,
                        "jev_top_choice": names.get(
                            response["action_choice"], response["action_choice"]
                        ),
                        "top_probabilities": {names.get(k, k): round(v, 2) for k, v in top},
                        "presenting_now": round(response["presenting_now_probability"], 2),
                        "result": "do nothing"
                        if selection.choice == "c0"
                        else names.get(selection.choice, selection.choice),
                    }
                )
                print(json.dumps(rows[-1]), flush=True)
    finally:
        await jev.aclose()
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    if len(sys.argv) != 3 or not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("Usage: TYPESAFE_API_KEY=... python probe.py <input.json> <output.json>")
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
