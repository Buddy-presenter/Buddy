"""Large real-Jev streaming test (#270): old main vs this PR and its variants.

~280 labelled sentences on the Northwind deck, none used in the earlier 80-sentence test:
the unused single-sentence Northwind cases plus new_cases.json (hand-written
questions, previews, hedges, recalls, intros, logistics, jokes and natural commands). Each is
stretched into a run-on sentence (lead-in + sentence + neutral ending, no pause) and spoken one
word every 0.4 s. Every check is a real Jev call with the production decision passage.

Usage (real Jev calls, about 2,700 per version and run):
  TYPESAFE_API_KEY=... python evaluation/continuous-listening/big_eval.py [version ...]
ROUNDS (default 2) sets the runs per version. Writes
records/big_rows_<version>_run<n><suffix>.json and records/BIG_RESULTS<suffix>.json
(RESULTS_SUFFIX defaults to "-rerun"). "old" adds the former unfinished-speech note to the
passage by hand; every version replays the desktop scheduling rules in this file.

Versions (all on the same sentences, each run twice for reliability):
  old                   main today: 3 checks per sentence then wait, 1 at a time, and the
                        "speech is ongoing" note on unfinished speech
  pr                    this PR as pushed: check every ~2 words, 2 at once, no note
  pr_guards             + question/preview/hedge/recall guards on unfinished speech
  pr_confirm            + confirmation (two answers in a row must agree mid-sentence)
  pr_confirm_guards     + both
  pr_fastconfirm_guards + both, but a mid-sentence answer at >= 85% confidence acts at once

Measured: commands done correctly, wrong actions (on sentences that should not act, and wrong
item on those that should), timing relative to the end of the command (negative = before the
presenter finishes it), Jev calls, tokens and cost.
"""

import asyncio
import importlib.util
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / s / "src") for s in ("backend", "shared", "frontend")]
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
spec = importlib.util.spec_from_file_location("canary", ROOT / "scripts/quality_canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)
import buddy_api.agent_provider as ap  # noqa: E402
from buddy_desktop.speech_guards import wait_for_end  # noqa: E402

WORD_S = 0.4
PRICE_PER_M = 0.042
PARALLEL = 15
VERSIONS = {
    #                       growth, capacity, max_partial, note, confirm, guards, fast
    "old": (1, 1, 3, True, False, False, None),
    "pr": (10, 2, 60, False, False, False, None),
    "pr_guards": (10, 2, 60, False, False, True, None),
    "pr_confirm": (10, 2, 60, False, True, False, None),
    "pr_confirm_guards": (10, 2, 60, False, True, True, None),
    "pr_fastconfirm_guards": (10, 2, 60, False, True, True, 0.85),
}
LEADS = ["so as you can see here", "okay and now", "right so moving along", "alright everyone"]
TAILS = [
    "and that is really what I wanted everyone to keep in mind today",
    "because it explains a lot of what happened over the last few months",
    "and I think the whole team can be proud of that",
    "which was honestly a bit of a surprise for all of us",
]
ACT = {"explicit_command", "explicit_nav", "named_item", "stated_value", "topic_nav"}
STAY = {"stay_narration", "stay_negated_question_recall"}


def sentences():
    data = json.loads((ROOT / "tests/fixtures/quality/northwind.json").read_text(encoding="utf-8"))
    rng = random.Random(270)
    single = [c for c in data["cases"] if len(c["segments"]) == 1]
    used = rng.sample([c for c in single if c["category"] in ACT], 40) + rng.sample(
        [c for c in single if c["category"] in STAY], 40
    )
    used_ids = {id(c) for c in used}
    pool = [c for c in single if id(c) not in used_ids]
    # (regressions.json uses a different deck, so it is not part of this Northwind test)
    new = json.loads((HERE / "inputs" / "new_cases.json").read_text(encoding="utf-8"))["cases"]
    pool += new
    out = []
    for i, case in enumerate(pool):
        core = case["segments"][0].rstrip(".!?")
        lead, tail = LEADS[i % len(LEADS)], TAILS[i % len(TAILS)]
        words = f"{lead} {core} {tail}".split()
        out.append({**case, "words": words, "core_end": len(f"{lead} {core}".split())})
    return data, out


class Meter:
    def __init__(self):
        self.calls = 0
        self.chars = 0


async def run_sentence(case, result, jev, meter, version, semaphore):
    growth, capacity, max_partial, note, confirm, guards, fast = VERSIONS[version]
    words = case["words"]
    st = {
        "order": 0,
        "delivered": -1,
        "in_flight": 0,
        "last_len": 0,
        "pending": False,
        "action": None,
        "action_at": None,
        "candidate": None,
    }
    core_done = None

    def passage_for(count, final):
        text = " ".join(words[:count])
        source = SimpleNamespace(
            analysis=result, current=case["current"], focus="slide", focus_region=None
        )
        values = SimpleNamespace(
            segments=[SimpleNamespace(text=text)],
            provisional=not final,
            web_search=True,
            search_panel_open=False,
        )
        _c, targets, descriptions = canary.direct_current_options(source)
        passage = canary.decision_passage(source, values, descriptions)
        if note and not final:  # main's server added this to unfinished speech
            passage["latest_segment_status"] = "provisional stable prefix; speech is ongoing"
        return passage, targets, text

    async def check(count, final):
        st["order"] += 1
        order = st["order"]
        st["in_flight"] += 1
        st["last_len"] = len(" ".join(words[:count]))
        try:
            passage, targets, text = passage_for(count, final)
            async with semaphore:
                meter.calls += 1
                try:
                    selection = await jev.select(passage)
                except ap.AgentFailure:
                    return
            if order < st["delivered"] or st["action"] is not None:
                return
            st["delivered"] = order
            got = canary.label(canary.checked_selection(selection, targets, 1), selection)
            actionable = got not in ("c0", None) and not str(got).startswith(("search", "panel"))
            if not actionable:
                st["candidate"] = None
                return
            if not final and guards and wait_for_end(text):
                return  # Wait for the finished sentence.
            if (
                not final
                and confirm
                and st["candidate"] != got
                and (fast is None or selection.confidence < fast)
            ):
                st["candidate"] = got
                return
            st["action"], st["action_at"] = got, time.monotonic()
        finally:
            st["in_flight"] -= 1

    tasks = []
    for count in range(1, len(words) + 1):
        final = count == len(words)
        text_len = len(" ".join(words[:count]))
        due = text_len >= 12 and (
            final or (text_len - st["last_len"] >= growth and st["order"] < max_partial)
        )
        if due:
            if st["in_flight"] < capacity:
                tasks.append(asyncio.create_task(check(count, final)))
            else:
                st["pending"] = True
        elif st["pending"] and st["in_flight"] < capacity:
            st["pending"] = False
            tasks.append(asyncio.create_task(check(count, final)))
        if count == case["core_end"]:
            core_done = time.monotonic()
        await asyncio.sleep(WORD_S)
    if st["pending"]:
        tasks.append(asyncio.create_task(check(len(words), True)))
    await asyncio.gather(*tasks)
    expected = case.get("accept") or [case["expected"]]
    acted = st["action"]
    correct = acted is not None and any(canary.expected_matches(e, acted) for e in expected)
    return {
        "text": " ".join(words[: case["core_end"]]),
        "category": case.get("category"),
        "expected": case["expected"],
        "should_act": case["expected"] != "c0",
        "acted": acted,
        "correct": correct,
        "timing_s": round(st["action_at"] - core_done, 2) if correct else None,
    }


async def run_version(version, data, cases):
    result = canary.analysis(data)
    jev = ap.JevDecisionProvider(
        os.environ["TYPESAFE_API_KEY"], threshold=0.5, presenting_floor=0.4, deadline=3.0
    )
    meter = Meter()
    original = jev.client.stream

    def measured(*args, **kwargs):
        meter.chars += len(json.dumps(kwargs.get("json", ""), separators=(",", ":")))
        return original(*args, **kwargs)

    jev.client.stream = measured
    semaphore = asyncio.Semaphore(48)
    rows = []
    for i in range(0, len(cases), PARALLEL):
        rows += await asyncio.gather(
            *(
                run_sentence(c, result, jev, meter, version, semaphore)
                for c in cases[i : i + PARALLEL]
            )
        )
    await jev.aclose()
    return rows, meter


def summarise(rows, meter, cases):
    act = [r for r in rows if r["should_act"]]
    stay = [r for r in rows if not r["should_act"]]
    timings = sorted(r["timing_s"] for r in act if r["timing_s"] is not None)
    spoken_s = sum(len(c["words"]) for c in cases) * WORD_S
    cost = meter.chars / 4 / 1e6 * PRICE_PER_M
    return {
        "sentences": len(rows),
        "should_act": len(act),
        "should_not_act": len(stay),
        "commands_correct": sum(r["correct"] for r in act),
        "commands_correct_pct": round(100 * sum(r["correct"] for r in act) / len(act), 1),
        "wrong_on_should_not_act": sum(r["acted"] is not None for r in stay),
        "wrong_on_should_not_act_pct": round(
            100 * sum(r["acted"] is not None for r in stay) / len(stay), 1
        ),
        "wrong_item_on_should_act": sum(r["acted"] is not None and not r["correct"] for r in act),
        "timing_median_s": statistics.median(timings) if timings else None,
        "timing_p90_s": timings[int(len(timings) * 0.9)] if timings else None,
        "jev_calls": meter.calls,
        "calls_per_sentence": round(meter.calls / len(rows), 1),
        "tokens_per_call": round(meter.chars / 4 / max(1, meter.calls)),
        "cost_per_presenting_hour_usd": round(cost / (spoken_s / 3600), 3),
    }


async def main():
    data, cases = sentences()
    rounds = int(os.environ.get("ROUNDS", "2"))
    versions = sys.argv[1:] or list(VERSIONS)
    out = HERE / "records" / f"BIG_RESULTS{SUFFIX}.json"
    report = json.loads(out.read_text()) if out.exists() else {}
    print(f"{len(cases)} sentences", flush=True)
    for run in range(1, rounds + 1):
        for version in versions:
            rows, meter = await run_version(version, data, cases)
            summary = summarise(rows, meter, cases)
            report.setdefault(version, {})[f"run{run}"] = summary
            (HERE / "records" / f"big_rows_{version}_run{run}{SUFFIX}.json").write_text(
                json.dumps(rows, indent=1), encoding="utf-8", newline="\n"
            )
            out.write_text(json.dumps(report, indent=1), encoding="utf-8", newline="\n")
            print(version, f"run{run}", json.dumps(summary), flush=True)


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main())
