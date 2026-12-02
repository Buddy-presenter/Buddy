"""Offline scoring of the continuous-listening study from records/ (no provider calls).

Accuracy, wrong actions and timing come from the per-sentence rows. Jev calls, tokens and cost
were metered per run, not per sentence, so they are copied from the harness's run-level output
(BIG_RESULTS.json, LIVE_RESULTS.json) and marked as such.
"""

import json
import statistics
from pathlib import Path

VERSIONS = {
    "old": "main (old)",
    "pr": "every ~2 words, no safeguard",
    "pr_guards": "+ guards only",
    "pr_confirm": "+ confirmation only",
    "pr_confirm_guards": "+ confirmation + guards",
    "pr_fastconfirm_guards": "+ fast confirmation + guards (shipped)",
}
LIVE_MODES = ("old", "two_words", "two_words_confirm")
METERED = ("jev_calls", "calls_per_sentence", "tokens_per_call", "cost_per_presenting_hour_usd")
AMBIGUOUS = "ambiguous_or_offtopic"


def load(here, name):
    return json.loads((here / "records" / name).read_text("utf-8"))


def scored(rows, timing):
    act = [r for r in rows if r["should_act"]]
    stay = [r for r in rows if not r["should_act"]]
    times = sorted(r[timing] for r in act if r[timing] is not None)
    ambiguous = [r for r in stay if r["category"] == AMBIGUOUS]
    return {
        "sentences": len(rows),
        "should_act": len(act),
        "should_not_act": len(stay),
        "commands_correct": sum(r["correct"] for r in act),
        "commands_correct_pct": round(100 * sum(r["correct"] for r in act) / len(act), 1),
        "wrong_on_should_not_act": sum(r["acted"] is not None for r in stay),
        "wrong_item_on_should_act": sum(r["acted"] is not None and not r["correct"] for r in act),
        "timing_median_s": statistics.median(times) if times else None,
        "timing_p90_s": times[int(len(times) * 0.9)] if times else None,
        "ambiguous_should_not_act": len(ambiguous),
        "acted_on_ambiguous": sum(r["acted"] is not None for r in ambiguous),
    }


def summarize(here: Path) -> dict:
    big_meter = load(here, "BIG_RESULTS.json")
    big = {}
    for version in VERSIONS:
        big[version] = {}
        for run in ("run1", "run2"):
            rows = load(here, f"big_rows_{version}_{run}.json")
            metered = {k: big_meter[version][run][k] for k in METERED}
            big[version][run] = {**scored(rows, "timing_s"), "metered_per_run": metered}
    live_meter = load(here, "LIVE_RESULTS.json")
    live = {}
    for mode in LIVE_MODES:
        rows = load(here, f"rows_{mode}.json")
        metered = {
            k: live_meter[mode][k]
            for k in ("jev_calls", "calls_per_sentence", "input_tokens_per_call")
        }
        live[mode] = {**scored(rows, "delay_s"), "metered_per_run": metered}
    summary = {
        "big": big,
        "live": live,
        "live_modes_without_rows": sorted(set(live_meter) - set(LIVE_MODES)),
        "simulation_published_summary_only": load(here, "RESULTS.json"),
    }
    rerun = here / "records" / "simulation_rows-2026-12-02.json"
    if rerun.exists():
        rows = json.loads(rerun.read_text("utf-8"))
        summary["simulation_rerun"] = {
            mode: {
                "utterances": len(rs),
                "command_checked_before_sentence_end": sum(
                    r["caught_before_sentence_end"] for r in rs
                ),
                "median_delay_s": statistics.median(d)
                if (d := [r["delay_s"] for r in rs if r["delay_s"] is not None])
                else None,
                "max_delay_s": max(d) if d else None,
                "checks_per_utterance": round(statistics.mean(r["checks"] for r in rs), 1),
            }
            for mode, rs in rows.items()
        }
    return summary


def seconds(value):
    return "–" if value is None else f"{value:+.2f}"


def render(summary: dict) -> str:
    lines = [
        "**276 run-on sentences, real Jev (two runs: run 1 / run 2)**",
        "",
        "| Version | Commands correct | Wrong action (of 111) | Wrong item (of 165) "
        "| Timing median, s | Slowest 10%, s | Acted on ambiguous | Jev calls per sentence |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for version, title in VERSIONS.items():
        r1, r2 = summary["big"][version]["run1"], summary["big"][version]["run2"]
        lines.append(
            f"| {title} | {r1['commands_correct_pct']}% / {r2['commands_correct_pct']}% "
            f"| {r1['wrong_on_should_not_act']} / {r2['wrong_on_should_not_act']} "
            f"| {r1['wrong_item_on_should_act']} / {r2['wrong_item_on_should_act']} "
            f"| {seconds(r1['timing_median_s'])} / {seconds(r2['timing_median_s'])} "
            f"| {seconds(r1['timing_p90_s'])} / {seconds(r2['timing_p90_s'])} "
            f"| {r1['acted_on_ambiguous']} / {r2['acted_on_ambiguous']} of "
            f"{r1['ambiguous_should_not_act']} "
            f"| {r1['metered_per_run']['calls_per_sentence']} / "
            f"{r2['metered_per_run']['calls_per_sentence']} |"
        )
    shipped = summary["big"]["pr_fastconfirm_guards"]["run1"]["metered_per_run"]
    lines += [
        "",
        "Timing is relative to the last word of the command: negative is before the presenter "
        "finishes it. Jev calls, tokens and cost are metered per run, not per sentence; for the "
        f"shipped version run 1: {shipped['jev_calls']} calls, {shipped['tokens_per_call']} "
        f"tokens per call, ${shipped['cost_per_presenting_hour_usd']} per presenting hour.",
        "",
        "**80 run-on sentences, real Jev (one run)**",
        "",
        "| Mode | Commands correct | Wrong action (of 40) | Wrong item | Delay median, s "
        "| Slowest 10%, s | Jev calls per sentence |",
        "|---|---|---|---|---|---|---|",
    ]
    for mode, r in summary["live"].items():
        lines.append(
            f"| {mode} | {r['commands_correct']}/{r['should_act']} "
            f"| {r['wrong_on_should_not_act']} | {r['wrong_item_on_should_act']} "
            f"| {seconds(r['timing_median_s'])} | {seconds(r['timing_p90_s'])} "
            f"| {r['metered_per_run']['calls_per_sentence']} |"
        )
    missing = ", ".join(summary["live_modes_without_rows"])
    lines += [
        "",
        f"Modes with a run-level summary but no per-sentence rows: {missing}.",
        "",
        "**Scheduling simulation, 20 utterances, fake 0.8 s Jev**",
        "",
        "| Run | Mode | Command checked before the sentence ended | Median delay, s "
        "| Max delay, s | Checks per utterance |",
        "|---|---|---|---|---|---|",
    ]
    runs = [("30 Nov 2026 (summary only)", summary["simulation_published_summary_only"])]
    if "simulation_rerun" in summary:
        runs.append(("2 Dec 2026 rerun (per-utterance records)", summary["simulation_rerun"]))
    for title, result in runs:
        for mode, r in result.items():
            lines.append(
                f"| {title} | {mode} | {r['command_checked_before_sentence_end']}/"
                f"{r['utterances']} | {seconds(r['median_delay_s'])} "
                f"| {seconds(r['max_delay_s'])} | {r['checks_per_utterance']} |"
            )
    return "\n".join(lines)
