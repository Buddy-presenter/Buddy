"""Production-path check on the 85 visual-reference sentences, with and without the image.

Uses the server's own image handling (`passage["slide_image"]`) and item positions in the
option text. Render the images first: python evaluation/slide-image/run.py --render-only vision

Usage (real Jev calls, 170):
  TYPESAFE_API_KEY=... python evaluation/slide-image/production_check.py
Writes records/production-check<RESULTS_SUFFIX>.json (default suffix "-rerun").
The 27 Nov 2026 run of this check printed its totals only; no per-case record was kept.
"""

import asyncio
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "shared" / "src")]
import buddy_api.agent_provider as ap  # noqa: E402
from buddy_api.presentation_agent import (  # noqa: E402
    checked_selection,
    decision_passage,
    direct_current_options,
)

_spec = importlib.util.spec_from_file_location(
    "jev_only_run", ROOT / "evaluation" / "jev-only-at-scale" / "run.py"
)
_jev_only = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_jev_only)
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")


async def main():
    deck = json.loads((HERE / "inputs" / "vision.json").read_text(encoding="utf-8"))
    result = _jev_only.analysis(deck)
    jev = ap.JevDecisionProvider(os.environ["TYPESAFE_API_KEY"], deadline=3.0)
    sem = asyncio.Semaphore(4)

    async def one(case, with_image):
        source = SimpleNamespace(
            analysis=result, current=case["current"], focus="slide", focus_region=None
        )
        values = SimpleNamespace(
            segments=[SimpleNamespace(text=s) for s in case["segments"]],
            provisional=False,
            web_search=True,
        )
        async with sem:
            _c, targets, descriptions = direct_current_options(source)
            passage = decision_passage(source, values, descriptions)
            if with_image:
                image = HERE / "images" / f"vision-{case['current']}.png"
                passage["slide_image"] = ("png", image.read_bytes())
            started = time.perf_counter()
            try:
                selection = await jev.select(passage)
                got = _jev_only.label(checked_selection(selection, targets, 1), selection)
            except ap.AgentFailure as exc:
                got = "error:" + exc.code
            ms = (time.perf_counter() - started) * 1000
        return {
            **case,
            "condition": "image" if with_image else "no image",
            "got": got,
            "ms": ms,
            "correct": got == case["expected"],
        }

    rows = []
    try:
        for with_image in (False, True):
            rows += await asyncio.gather(*(one(c, with_image) for c in deck["cases"]))
    finally:
        await jev.aclose()
    (HERE / "records" / f"production-check{SUFFIX}.json").write_text(
        json.dumps(rows, indent=1), encoding="utf-8", newline="\n"
    )
    for cond in ("no image", "image"):
        mine = [r for r in rows if r["condition"] == cond]
        print(f"production code, {cond}: {sum(r['correct'] for r in mine)}/{len(mine)}")


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main())
