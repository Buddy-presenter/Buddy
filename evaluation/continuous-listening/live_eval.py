"""Real-Jev streaming test (#270): how often Buddy checks, what it costs, how fast it acts.

80 labelled Northwind cases (40 that should act, 40 that should not) are stretched into
run-on sentences (lead-in words + the case + more words, no pause) and "spoken" one word every
0.4 s. Buddy's scheduling rule decides when to check; every check is a REAL Jev call built with
the production decision passage. Answers are handled as the desktop does: the newest answer
wins, an older one arriving late is dropped, the first accepted action is the one that runs.

Modes:
  two_words : re-check after ~2 new words, 2 checks in flight (this PR before this step)
  every_word: re-check on every new word, 4 checks in flight

Usage (real Jev calls):
  TYPESAFE_API_KEY=... python evaluation/continuous-listening/live_eval.py [mode ...]
Writes records/rows_<mode><suffix>.json and records/LIVE_RESULTS<suffix>.json
(RESULTS_SUFFIX defaults to "-rerun").

Reported per mode: Jev calls per sentence, input tokens per call (request size / 4), cost at
$0.042 per million input tokens, commands acted on correctly, delay after the command's last
word, and wrong actions on sentences that should not act.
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

WORD_S = 0.4
PRICE_PER_M = 0.042  # USD per million input tokens; output tokens are free.
# (growth chars, checks in flight, max checks before the sentence ends)
MODES = {
    "old": (1, 1, 3),
    "two_words": (10, 2, 60),
    "every_word": (1, 4, 120),
    "two_words_confirm": (10, 2, 60),
}
# Confirmation: an action from an unfinished sentence runs only when two answers in a row
# agree on it; an answer for the finished sentence acts at once.
CONFIRM = {"two_words_confirm"}
LEADS = [
    "so as you can see here",
    "okay and now",
    "right so moving along",
    "alright everyone",
]
TAILS = [  # Neutral narration: nothing here should suggest an action by itself.
    "and that is really what I wanted everyone to keep in mind today",
    "because it explains a lot of what happened over the last few months",
    "and I think the whole team can be proud of that",
    "which was honestly a bit of a surprise for all of us",
]
ACT = {"explicit_command", "explicit_nav", "named_item", "stated_value", "topic_nav"}
STAY = {"stay_narration", "stay_negated_question_recall"}


def cases():
    data = json.loads((ROOT / "tests/fixtures/quality/northwind.json").read_text(encoding="utf-8"))
    rng = random.Random(270)
    single = [c for c in data["cases"] if len(c["segments"]) == 1]
    act = rng.sample([c for c in single if c["category"] in ACT], 40)
    stay = rng.sample([c for c in single if c["category"] in STAY], 40)
    out = []
    for i, case in enumerate(act + stay):
        core = case["segments"][0].rstrip(".!?")
        lead, tail = LEADS[i % len(LEADS)], TAILS[i % len(TAILS)]
        words = f"{lead} {core} {tail}".split()
        out.append({**case, "words": words, "core_end": len(f"{lead} {core}".split())})
    return data, out


class Counter:
    def __init__(self):
        self.calls = 0
        self.chars = 0


async def run_sentence(case, result, jev, counter, mode, semaphore):
    growth, capacity, max_partial = MODES[mode]
    words = case["words"]
    current = case["current"]
    state = {
        "order": 0,
        "delivered": -1,
        "in_flight": 0,
        "last_len": 0,
        "pending": False,
        "action": None,
        "action_at": None,
        "done": False,
        "candidate": None,
        "answers": [],
    }

    def passage_for(count, final):
        text = " ".join(words[:count])
        source = SimpleNamespace(analysis=result, current=current, focus="slide", focus_region=None)
        values = SimpleNamespace(
            segments=[SimpleNamespace(text=text)],
            provisional=not final,
            web_search=True,
            search_panel_open=False,
        )
        _c, targets, descriptions = canary.direct_current_options(source)
        return canary.decision_passage(source, values, descriptions), targets

    async def check(count, final):
        state["order"] += 1
        order = state["order"]
        state["in_flight"] += 1
        state["last_len"] = len(" ".join(words[:count]))
        try:
            passage, targets = passage_for(count, final)
            async with semaphore:
                counter.calls += 1
                try:
                    selection = await jev.select(passage)
                except ap.AgentFailure:
                    return
            if order < state["delivered"] or state["action"] is not None:
                return
            got = canary.label(canary.checked_selection(selection, targets, 1), selection)
            state["delivered"] = order
            state["answers"].append((count, got))
            actionable = got not in ("c0", "stay", None) and not str(got).startswith(
                ("search", "panel")
            )
            if not actionable:
                state["candidate"] = None
                return
            if mode in CONFIRM and not final and state["candidate"] != got:
                state["candidate"] = got  # Wait for the next answer to agree.
                return
            state["action"], state["action_at"] = got, time.monotonic()
        finally:
            state["in_flight"] -= 1

    tasks = []
    for count in range(1, len(words) + 1):
        final = count == len(words)
        text_len = len(" ".join(words[:count]))
        due = text_len >= 12 and (
            final or (text_len - state["last_len"] >= growth and state["order"] < max_partial)
        )
        if due:
            if state["in_flight"] < capacity:
                tasks.append(asyncio.create_task(check(count, final)))
            else:
                state["pending"] = True
        elif state["pending"] and state["in_flight"] < capacity:
            state["pending"] = False
            tasks.append(asyncio.create_task(check(count, final)))
        if count == case["core_end"]:
            core_done = time.monotonic()
        await asyncio.sleep(WORD_S)
    await asyncio.gather(*tasks)
    expected = case.get("accept") or [case["expected"]]
    acted = state["action"]
    correct = acted is not None and any(canary.expected_matches(e, acted) for e in expected)
    return {
        "text": " ".join(words),
        "core": " ".join(words[: case["core_end"]]),
        "expected": case["expected"],
        "answers": state["answers"],
        "category": case["category"],
        "should_act": case["expected"] != "c0",
        "acted": acted,
        "correct": correct,
        "delay_s": round(state["action_at"] - core_done, 2) if correct else None,
    }


async def run_mode(mode, data, sentences):
    result = canary.analysis(data)
    jev = ap.JevDecisionProvider(
        os.environ["TYPESAFE_API_KEY"], threshold=0.5, presenting_floor=0.4, deadline=3.0
    )
    counter = Counter()
    original = jev.client.stream

    def measured(*args, **kwargs):  # Jev requests are streamed; count the JSON sent.
        counter.chars += len(json.dumps(kwargs.get("json", ""), separators=(",", ":")))
        return original(*args, **kwargs)

    jev.client.stream = measured
    semaphore = asyncio.Semaphore(64)
    started = time.monotonic()
    rows = []
    for i in range(0, len(sentences), 10):  # 10 presenters talking at once, independently
        rows += await asyncio.gather(
            *(run_sentence(c, result, jev, counter, mode, semaphore) for c in sentences[i : i + 10])
        )
    await jev.aclose()
    (HERE / "records" / f"rows_{mode}{SUFFIX}.json").write_text(
        json.dumps(rows, indent=1), encoding="utf-8", newline="\n"
    )
    act = [r for r in rows if r["should_act"]]
    stay = [r for r in rows if not r["should_act"]]
    delays = [r["delay_s"] for r in act if r["delay_s"] is not None]
    tokens = counter.chars / 4 / max(1, counter.calls)
    cost = counter.chars / 4 / 1e6 * PRICE_PER_M
    spoken_s = sum(len(c["words"]) for c in sentences) * WORD_S
    return {
        "sentences": len(rows),
        "jev_calls": counter.calls,
        "calls_per_sentence": round(counter.calls / len(rows), 1),
        "calls_per_spoken_minute": round(counter.calls / (spoken_s / 60), 1),
        "input_tokens_per_call": round(tokens),
        "cost_usd_this_test": round(cost, 5),
        "cost_usd_per_presenting_hour": round(cost / (spoken_s / 3600), 4),
        "commands_acted_correctly": f"{sum(r['correct'] for r in act)}/{len(act)}",
        "median_delay_after_command_s": statistics.median(delays) if delays else None,
        "p90_delay_s": sorted(delays)[int(len(delays) * 0.9)] if delays else None,
        "wrong_actions_on_should_not_act": (
            f"{sum(r['acted'] is not None for r in stay)}/{len(stay)}"
        ),
        "wrong_action_on_should_act": sum(r["acted"] is not None and not r["correct"] for r in act),
        "wall_s": round(time.monotonic() - started),
    }


async def main():
    data, sentences = cases()
    report = {}
    for mode in sys.argv[1:] or MODES:
        report[mode] = await run_mode(mode, data, sentences)
        print(mode, json.dumps(report[mode]), flush=True)
    out = HERE / "records" / f"LIVE_RESULTS{SUFFIX}.json"
    old = json.loads(out.read_text()) if out.exists() else {}
    out.write_text(json.dumps({**old, **report}, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main())
