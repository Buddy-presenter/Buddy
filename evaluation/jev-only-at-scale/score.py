"""Offline scoring of the Jev-only study from records/ (no provider calls).

Metrics follow the original analysis script. Two pairings of the Jev-only rows with the Cohere
sample are reported:
- by case: the Jev-only row of each sampled case (`sampled`), 210 rows, one per Cohere row;
- by sentence text (as first published): every Jev-only row whose (current slide, sentences)
  equals a sampled case. Repeated cases in deck10/deck40 add 10 rows, giving 220.
"""

import json
import statistics
from collections import Counter
from pathlib import Path

DECKS = ("deck10", "deck40", "deck120", "northwind")
VARIANTS = {
    "": "Jev only, #253 prototype (published)",
    "-fix257": "Reset and future plans (#258), first run",
    "-fix257b": "Reset and future plans (#258), second run",
    "-ctx1": "Earlier sentences carry the topic (#262)",
}
CONTEXT = {
    "context_pronoun",
    "context_correction",
    "context_carryover",
    "context_contrast",
    "context_deferral",
    "context_multi_segment",
}


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))] if values else None


def metrics(rows):
    if not rows:
        return None
    n = len(rows)
    ok = sum(r["correct"] for r in rows)
    stay = [r for r in rows if r["expected"] == "c0"]
    act = [r for r in rows if r["expected"] != "c0"]
    total = [r["total_ms"] for r in rows if not r["got"].startswith("error")]
    jev = [r["jev_ms"] for r in rows if r.get("jev_ms")]
    retrieval = [r["retrieval_ms"] for r in rows if r.get("retrieval_ms")]
    ctx = [r for r in rows if r["category"] in CONTEXT]
    return {
        "n": n,
        "correct": ok,
        "accuracy": round(ok / n, 4),
        "errors": sum(r["got"].startswith("error") for r in rows),
        "false_actions_on_do_nothing": sum(
            r["got"] != "c0" and not r["got"].startswith("error") for r in stay
        ),
        "do_nothing_cases": len(stay),
        "action_cases": len(act),
        "missed_actions": sum(r["got"] == "c0" for r in act),
        "wrong_target": sum(
            r["got"] not in ("c0", r["expected"]) and not r["got"].startswith("error") for r in act
        ),
        "false_searches": sum(r["got"].startswith("search") for r in rows),
        "context_correct": sum(r["correct"] for r in ctx),
        "context_n": len(ctx),
        "context_accuracy": round(sum(r["correct"] for r in ctx) / len(ctx), 4) if ctx else None,
        "latency_mean_ms": round(statistics.fmean(total), 1) if total else None,
        "latency_p50_ms": round(pct(total, 0.5), 1) if total else None,
        "latency_p95_ms": round(pct(total, 0.95), 1) if total else None,
        "retrieval_mean_ms": round(statistics.fmean(retrieval), 1) if retrieval else 0,
        "jev_mean_ms": round(statistics.fmean(jev), 1) if jev else None,
        "topic_fastpath": sum(r.get("route") == "topic_fastpath" for r in rows),
        "options_median": statistics.median([r.get("options", 0) for r in rows]),
    }


def key(row):
    return row["current"], tuple(row["segments"])


def load(here, deck, variant=""):
    return json.loads((here / "records" / f"results-{deck}{variant}.json").read_text("utf-8"))


def summarize(here: Path) -> dict:
    groups: dict[str, list] = {"all": [], "by_case": [], "by_text": [], "cohere": []}
    decks, repeats = {}, {}
    for deck in DECKS:
        data = load(here, deck)
        direct = [r for r in data["rows"] if r["mode"] == "direct"]
        cohere = [r for r in data["rows"] if r["mode"] == "semantic"]
        sampled = {key(r) for r in cohere}
        by_text = [r for r in direct if key(r) in sampled]
        by_case = [r for r in direct if r.get("sampled")]
        counts = Counter(key(r) for r in direct)
        decks[deck] = {
            "slides": data["slides"],
            "jev_only_all": metrics(direct),
            "jev_only_paired_by_case": metrics(by_case),
            "jev_only_paired_by_text": metrics(by_text),
            "cohere_plus_jev_paired": metrics(cohere),
        }
        repeats[deck] = {
            "cases": len(direct),
            "distinct_cases": len(counts),
            "repeated_cases": len(direct) - len(counts),
            "paired_rows_by_case": len(by_case),
            "paired_rows_by_text": len(by_text),
        }
        for name, rows in (
            ("all", direct),
            ("by_case", by_case),
            ("by_text", by_text),
            ("cohere", cohere),
        ):
            groups[name] += rows
    misses = Counter(r["category"] for r in groups["all"] if not r["correct"])
    variants = {}
    for suffix, title in VARIANTS.items():
        rows = [r for deck in DECKS for r in load(here, deck, suffix)["rows"]]
        m = metrics([r for r in rows if r["mode"] == "direct"])
        variants[suffix.lstrip("-") or "published"] = {"title": title, **m}
    latency = json.loads((here / "records" / "cohere_latency.json").read_text("utf-8"))
    return {
        "decks": decks,
        "overall": {
            "jev_only_all": metrics(groups["all"]),
            "jev_only_paired_by_case": metrics(groups["by_case"]),
            "jev_only_paired_by_text": metrics(groups["by_text"]),
            "cohere_plus_jev_paired": metrics(groups["cohere"]),
        },
        "repeated_cases": repeats,
        "jev_only_misses_by_category": dict(sorted(misses.items(), key=lambda kv: -kv[1])),
        "variants": variants,
        "cohere_query_embedding_latency_ms": latency,
    }


def cell(m):
    return f"{m['correct']}/{m['n']} ({m['accuracy']:.1%})"


def render(summary: dict) -> str:
    runs = (
        ("Jev only, all cases", "jev_only_all"),
        ("Jev only, paired by case", "jev_only_paired_by_case"),
        ("Jev only, paired by sentence text (published)", "jev_only_paired_by_text"),
        ("Cohere + Jev, paired", "cohere_plus_jev_paired"),
    )
    lines = [
        "**All decks**",
        "",
        "| Run | Correct | False actions | Missed | Wrong target | Errors | Context "
        "| Mean ms | p50 | p95 | Jev ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for title, name in runs:
        m = summary["overall"][name]
        lines.append(
            f"| {title} | {cell(m)} | {m['false_actions_on_do_nothing']}/{m['do_nothing_cases']} "
            f"| {m['missed_actions']} of {m['action_cases']} | {m['wrong_target']} "
            f"| {m['errors']} | {m['context_correct']}/{m['context_n']} "
            f"({m['context_accuracy']:.1%}) | {m['latency_mean_ms']} | {m['latency_p50_ms']} "
            f"| {m['latency_p95_ms']} | {m['jev_mean_ms']} |"
        )
    lines += [
        "",
        "The Cohere + Jev mean/p50/p95 include a 0.75 s pacing wait for the trial key. Measured "
        "alone, one request at a time (aggregate only, n = "
        f"{summary['cohere_query_embedding_latency_ms']['n']}), a Cohere query embedding took "
        f"{summary['cohere_query_embedding_latency_ms']['mean_ms']} ms mean, "
        f"{summary['cohere_query_embedding_latency_ms']['p50_ms']} ms p50 and "
        f"{summary['cohere_query_embedding_latency_ms']['p95_ms']} ms p95.",
        "",
        "**By deck**",
        "",
        "| Deck | Slides | Jev only, all | Jev only, paired by case | Jev only, paired by text "
        "| Cohere + Jev, paired | Jev only, context |",
        "|---|---|---|---|---|---|---|",
    ]
    for deck, d in summary["decks"].items():
        ctx = d["jev_only_all"]
        lines.append(
            f"| {deck} | {d['slides']} | {cell(d['jev_only_all'])} "
            f"| {cell(d['jev_only_paired_by_case'])} | {cell(d['jev_only_paired_by_text'])} "
            f"| {cell(d['cohere_plus_jev_paired'])} "
            f"| {ctx['context_correct']}/{ctx['context_n']} ({ctx['context_accuracy']:.1%}) |"
        )
    lines += [
        "",
        "**Repeated cases**",
        "",
        "| Deck | Cases | Distinct | Repeats | Paired rows by case | Paired rows by text |",
        "|---|---|---|---|---|---|",
    ]
    for deck, r in summary["repeated_cases"].items():
        lines.append(
            f"| {deck} | {r['cases']} | {r['distinct_cases']} | {r['repeated_cases']} "
            f"| {r['paired_rows_by_case']} | {r['paired_rows_by_text']} |"
        )
    lines += [
        "",
        "**Later runs on the same 1,020 cases (Jev only)**",
        "",
        "| Run | Correct | False actions | Context | Errors |",
        "|---|---|---|---|---|",
    ]
    for v in summary["variants"].values():
        lines.append(
            f"| {v['title']} | {cell(v)} | {v['false_actions_on_do_nothing']}/"
            f"{v['do_nothing_cases']} | {v['context_correct']}/{v['context_n']} "
            f"| {v['errors']} |"
        )
    misses = ", ".join(f"{k} {v}" for k, v in summary["jev_only_misses_by_category"].items())
    lines += ["", f"Jev-only misses by category (published run, all cases): {misses}."]
    return "\n".join(lines)
