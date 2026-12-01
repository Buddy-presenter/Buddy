"""Does giving Jev the current slide image help it choose among the same saved actions?

Four conditions on identical sentences, same Jev model, thresholds and instructions:
full / thin analysis x without / with the current slide image. "thin" simulates a weak saved
analysis: the slide summary is only the title and each action is only "Show region N". Slide
images are drawn from the deck: one coloured card or chart per saved item, left to right in
saved order, with its real label and value.

The recorded run (records/, 27 Nov 2026) attached the image by rewriting the provider request.
This harness uses the production field instead (`passage["slide_image"]`, added in #260), so on
current main the options also carry item positions. A rerun measures the shipped behaviour.

Usage (real Jev calls; four per sentence):
  TYPESAFE_API_KEY=... python evaluation/slide-image/run.py deck10 deck40 vision
  python evaluation/slide-image/run.py --render-only vision   (images only, no provider calls)
Writes images/ (not committed) and records/results-<set><RESULTS_SUFFIX>.json
(RESULTS_SUFFIX defaults to "-rerun" so the published records are not overwritten).
Fonts: Segoe UI and Arial Bold from BUDDY_EVAL_FONTS (default C:/Windows/Fonts).
"""

import asyncio
import contextlib
import contextvars
import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
from PIL import Image, ImageDraw, ImageFont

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
analysis, label = _jev_only.analysis, _jev_only.label

SETS = {
    "deck10": ROOT / "evaluation" / "jev-only-at-scale" / "inputs" / "deck10.json",
    "deck40": ROOT / "evaluation" / "jev-only-at-scale" / "inputs" / "deck40.json",
    "vision": HERE / "inputs" / "vision.json",
}
CONDITIONS = ("full", "full+image", "thin", "thin+image")
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
FONTS = Path(os.environ.get("BUDDY_EVAL_FONTS", "C:/Windows/Fonts"))
COLOURS = [
    ("red", (214, 48, 49)),
    ("blue", (9, 132, 227)),
    ("green", (0, 148, 50)),
    ("orange", (230, 126, 34)),
    ("purple", (142, 68, 173)),
]
TOKENS: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar("tokens", default=None)


def font(name, size):
    return ImageFont.truetype(str(FONTS / name), size)


def render(slide) -> bytes:
    """1280x720 slide: title, then one card per saved action, left to right, 2 rows max."""
    img = Image.new("RGB", (1280, 720), "white")
    d = ImageDraw.Draw(img)
    d.text(
        (60, 36), slide.get("title") or slide["id"], fill=(20, 20, 20), font=font("arialbd.ttf", 44)
    )
    n = len(slide["actions"])
    cols = min(n, 3) or 1
    w = (1280 - 120 - (cols - 1) * 30) // cols
    for j, a in enumerate(slide["actions"]):
        row, col = divmod(j, cols)
        x, y = 60 + col * (w + 30), 130 + row * 295
        _name, rgb = COLOURS[j % len(COLOURS)]
        d.rounded_rectangle((x, y, x + w, y + 270), 18, outline=rgb, width=5)
        d.text(
            (x + 22, y + 16),
            a.get("item", a["purpose"]).title(),
            fill=rgb,
            font=font("arialbd.ttf", 28),
        )
        if "value" in a:
            d.text(
                (x + 22, y + 62),
                f"{a['value']} {a['unit']}",
                fill=(20, 20, 20),
                font=font("arialbd.ttf", 36),
            )
            if "chart" in a["item"] or "rate" in a["item"] or "funnel" in a["item"]:
                for k in range(5):  # small bar chart
                    h = 20 + (a["value"] * (k + 3)) % 90
                    d.rectangle((x + 30 + k * 42, y + 250 - h, x + 60 + k * 42, y + 250), fill=rgb)
            else:
                d.text(
                    (x + 22, y + 150),
                    a.get("label", ""),
                    fill=(90, 90, 90),
                    font=font("segoeui.ttf", 26),
                )
        else:
            d.text(
                (x + 22, y + 70), a.get("text", ""), fill=(20, 20, 20), font=font("segoeui.ttf", 26)
            )
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def thin(deck):
    deck = json.loads(json.dumps(deck))
    for s in deck["slides"]:
        s["summary"] = s.get("title") or s["id"]
        for j, a in enumerate(s["actions"]):
            a["purpose"], a["text"] = f"Show region {j + 1}", f"Region {j + 1}"
    return deck


def images(name, deck):
    folder = HERE / "images"
    folder.mkdir(exist_ok=True)
    out = {}
    for slide in deck["slides"]:
        out[slide["id"]] = render(slide)
        (folder / f"{name}-{slide['id']}.png").write_bytes(out[slide["id"]])
    return out


class UsageTransport(httpx.AsyncBaseTransport):
    """Records each Jev answer's input-token count for the calling case."""

    def __init__(self):
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        await response.aread()
        tokens = TOKENS.get()
        if tokens is not None:
            with contextlib.suppress(ValueError, KeyError, TypeError):
                tokens.append(json.loads(response.content)["usage"]["input_tokens"])
        return response

    async def aclose(self):
        await self.inner.aclose()


async def one(cond, case, result, slide_images, jev, sem):
    source = SimpleNamespace(
        analysis=result,
        current=case["current"],
        focus=case.get("focus", "slide"),
        focus_region=None,
    )
    values = SimpleNamespace(
        segments=[SimpleNamespace(text=s) for s in case["segments"]],
        provisional=False,
        web_search=True,
    )
    tokens: list[int] = []
    async with sem:
        token = TOKENS.set(tokens)
        started = time.perf_counter()
        try:
            _c, targets, descriptions = direct_current_options(source)
            passage = decision_passage(source, values, descriptions)
            if cond.endswith("+image"):
                passage["slide_image"] = ("png", slide_images[case["current"]])
            selection = await jev.select(passage)
            got = label(checked_selection(selection, targets, len(case["segments"])), selection)
        except Exception as exc:  # noqa: BLE001 - provider failures count as errors
            got = "error:" + getattr(exc, "code", type(exc).__name__)
        ms = (time.perf_counter() - started) * 1000
        TOKENS.reset(token)
    return {
        **case,
        "condition": cond,
        "got": got,
        "ms": ms,
        "correct": got == case["expected"],
        "input_tokens": tokens[0] if tokens else None,
    }


async def main(names):
    jev = ap.JevDecisionProvider(
        os.environ["TYPESAFE_API_KEY"],
        httpx.AsyncClient(transport=UsageTransport(), timeout=10),
        deadline=3.0,
    )
    try:
        for name in names:
            deck = json.loads(SETS[name].read_text(encoding="utf-8"))
            slide_images = images(name, deck)
            results = {"full": analysis(deck), "thin": analysis(thin(deck))}
            sem = asyncio.Semaphore(4)
            rows = await asyncio.gather(
                *(
                    one(cond, case, results[cond.split("+")[0]], slide_images, jev, sem)
                    for case in deck["cases"]
                    for cond in CONDITIONS
                )
            )
            (HERE / "records" / f"results-{name}{SUFFIX}.json").write_text(
                json.dumps(rows, indent=1), encoding="utf-8", newline="\n"
            )
            for cond in CONDITIONS:
                mine = [r for r in rows if r["condition"] == cond]
                print(f"{name:7s} {cond:11s} {sum(r['correct'] for r in mine)}/{len(mine)}")
    finally:
        await jev.aclose()


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--render-only":
        for name in args[1:] or list(SETS):
            images(name, json.loads(SETS[name].read_text(encoding="utf-8")))
        sys.exit(0)
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main(args or list(SETS)))
