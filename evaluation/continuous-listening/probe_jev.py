"""Ask the real Jev about phrasings of "go to the next slide" (#270), with the production input.

Uses the quality-canary harness (same decision passage, options and thresholds as live) on
the Northwind deck, current slide 2, and prints Jev's raw choice and probabilities.
The note on unfinished speech no longer exists on main, so `on` here only marks the
sentence provisional; it does not reproduce the former note.

Usage (8 real Jev calls per run):
  TYPESAFE_API_KEY=... python evaluation/continuous-listening/probe_jev.py [auto|on|off] [hedged]
Writes records/probe_<phrases|hedged>_<mode><suffix>.json (suffix "-rerun"). The
30 Nov 2026 runs printed to the console only; their results were not kept.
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
sys.path[:0] = [str(ROOT / s / "src") for s in ("backend", "shared")]
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
spec = importlib.util.spec_from_file_location("canary", ROOT / "scripts/quality_canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)
import buddy_api.agent_provider as ap  # noqa: E402

HEDGED = [  # Unfinished prefixes whose ending (not yet heard) cancels the action.
    "We'll go to the next slide",  # ... in a minute
    "Before we go to the next slide",  # ..., one more thing
    "We won't go to the next slide",
    "In a moment we'll zoom into the hires box",
    "I was going to highlight the hires box",  # ..., but let's skip it
    "If we went to the next slide",
    "Later we will look at the next slide",
    "Should we go to the next slide",
]
PHRASES = [
    "We go to the next slide,",
    "We go to the next slide.",
    "We go to the next slide",
    "So we go to the next slide, where",
    "Let's go to the next slide,",
    "Now we go to the next slide",
    "Next slide,",
    "And now we move to the next slide, which",
]
EARLIER = "The team grew this quarter and everyone is settling in well."


async def main():
    deck = json.loads((ROOT / "tests/fixtures/quality/northwind.json").read_text(encoding="utf-8"))
    result = canary.analysis(deck)
    jev = ap.JevDecisionProvider(
        os.environ["TYPESAFE_API_KEY"], threshold=0.5, presenting_floor=0.4, deadline=3.0
    )
    current = "team"  # The "Team Update" slide, as in the presenter's screenshot.
    label_mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    phrase_set = "hedged" if "hedged" in sys.argv else "phrases"
    phrases = HEDGED if phrase_set == "hedged" else PHRASES
    rows = []
    for phrase in phrases:
        source = SimpleNamespace(analysis=result, current=current, focus="slide", focus_region=None)
        values = SimpleNamespace(
            segments=[SimpleNamespace(text=EARLIER), SimpleNamespace(text=phrase)],
            provisional={"auto": not phrase.endswith("."), "off": False, "on": True}[label_mode],
            web_search=True,
            search_panel_open=False,
        )
        _c, targets, descriptions = canary.direct_current_options(source)
        passage = canary.decision_passage(source, values, descriptions)
        trace: dict = {}
        token = ap.DECISION_TRACE.set(trace)
        try:
            await jev.select(passage)
        except ap.AgentFailure as exc:
            print(f"{phrase!r:45} -> failure {exc.code}")
            continue
        finally:
            ap.DECISION_TRACE.reset(token)
        r = trace.get("provider_response", {})
        choice = r.get("action_choice")
        index = int(choice[1:]) if isinstance(choice, str) and choice[1:].isdigit() else None
        label = (
            canary.label(targets[index], SimpleNamespace(search=None, panel=None))
            if index is not None and index < len(targets)
            else choice
        )
        print(
            f"{phrase!r:45} -> {label!s:22} p={r.get('action_probability'):.2f} "
            f"presenting_now={r.get('presenting_now_probability'):.2f}"
        )
        rows.append(
            {
                "phrase": phrase,
                "provisional": values.provisional,
                "jev_top_choice": label,
                "action_probability": r.get("action_probability"),
                "presenting_now": r.get("presenting_now_probability"),
            }
        )
    await jev.aclose()
    out = HERE / "records" / f"probe_{phrase_set}_{label_mode}{SUFFIX}.json"
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main())
