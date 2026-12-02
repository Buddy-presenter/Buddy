"""Record Jev's raw scores once, then score any threshold pair offline (score.py).

Jev's answer (chosen option, its probability, presenting_now) does not depend on Buddy's
thresholds, so one recording can be scored under any (confidence, presenting floor) pair. Sets:
the 300-sentence Northwind set, search (92), panel (57), fixed-bug regressions (24) and the
10/40/120-slide decks (720).

Usage (real Jev calls, about 1,200):
  TYPESAFE_API_KEY=... python evaluation/threshold-sweep/sweep.py
Writes records/recording<RESULTS_SUFFIX>.json (default suffix "-rerun").
Then: python scripts/rescore_evaluations.py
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

QUALITY = ROOT / "tests" / "fixtures" / "quality"
DECKS = ROOT / "evaluation" / "jev-only-at-scale" / "inputs"
SETS = {
    "northwind": QUALITY / "northwind.json",
    "search": QUALITY / "search.json",
    "panel": QUALITY / "panel.json",
    "regressions": QUALITY / "regressions.json",
    "deck10": DECKS / "deck10.json",
    "deck40": DECKS / "deck40.json",
    "deck120": DECKS / "deck120.json",
}
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
EXTRA = {
    "search_web": "search:web",
    "search_images": "search:images",
    "panel_close": "panel:close",
    "panel_scroll_down": "panel:scroll_down",
    "panel_scroll_up": "panel:scroll_up",
}


async def record() -> None:
    # The lowest allowed thresholds, so the provider never hides Jev's raw choice.
    jev = ap.JevDecisionProvider(
        os.environ["TYPESAFE_API_KEY"], threshold=0.5, presenting_floor=0.0, deadline=3.0
    )
    semaphore = asyncio.Semaphore(4)
    region = canary.Region(x=60, y=80, width=200, height=150)
    out = {}
    try:
        for name, path in SETS.items():
            data = json.loads(path.read_text(encoding="utf-8"))
            deck = data if "slides" in data else json.loads(SETS["northwind"].read_text("utf-8"))
            cases = data["cases"] if isinstance(data, dict) else data
            result = canary.analysis(deck)

            async def one(case, result=result):
                focus = case.get("focus", "slide")
                source = SimpleNamespace(
                    analysis=result,
                    current=case["current"],
                    focus=focus,
                    focus_region=None if focus == "slide" else region,
                )
                values = SimpleNamespace(
                    segments=[SimpleNamespace(text=t) for t in case["segments"]],
                    provisional=False,
                    web_search=True,
                    search_panel_open=bool(case.get("panel_open")),
                )
                async with semaphore:
                    _c, targets, descriptions = canary.direct_current_options(source)
                    passage = canary.decision_passage(source, values, descriptions)
                    trace: dict = {}  # Per-task trace slot, safe with concurrent requests.
                    token = ap.DECISION_TRACE.set(trace)
                    try:
                        await jev.select(passage)
                    except ap.AgentFailure as exc:
                        return {**case, "error": exc.code}
                    finally:
                        ap.DECISION_TRACE.reset(token)
                response = trace.get("provider_response")
                if response is None:
                    return {**case, "error": "no_trace"}
                labels = {
                    f"c{i}": canary.label(t, SimpleNamespace(search=None, panel=None))
                    for i, t in enumerate(targets)
                }
                labels.update(EXTRA)
                choice = response["action_choice"]
                return {
                    **case,
                    "choice": labels.get(choice, choice),
                    "probability": response["action_probability"],
                    "presenting": response["presenting_now_probability"],
                }

            out[name] = await asyncio.gather(*(one(c) for c in cases))
            print(name, len(out[name]), flush=True)
    finally:
        await jev.aclose()
    (HERE / "records" / f"recording{SUFFIX}.json").write_text(
        json.dumps(out, indent=1), encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(record())
