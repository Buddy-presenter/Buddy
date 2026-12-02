"""Jev only (every slide + every current-slide action) vs the Cohere shortlist + Jev.

Both modes run Buddy's production decision functions against the real providers:
- semantic: SemanticCandidates.retrieve (Cohere embedding of the speech) -> options() -> the
  confident-topic shortcut when it applies, else Jev.
- direct:   direct_current_options() -> Jev. No Cohere call.
The same JevDecisionProvider (web-search options on) decides in both modes.

Usage (paid provider calls, never run in CI):
  TYPESAFE_API_KEY=... python evaluation/jev-only-at-scale/run.py deck10 deck40 deck120 northwind
Optional: DIRECT_ONLY=1 skips the Cohere arm; RESULTS_SUFFIX names the output files
(records/results-<deck><suffix>.json; the default "-rerun" leaves the published records intact).
The Cohere arm reads COHERE_API_KEY, or the staging secret through the AWS profile in
COHERE_AWS_PROFILE (default buddy-staging-tools).
Keys are only held in memory.
"""

import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "shared" / "src")]

from buddy_api.agent_provider import AgentFailure, JevDecisionProvider  # noqa: E402
from buddy_api.analysis.contracts import AnalysisResult  # noqa: E402
from buddy_api.embeddings import CohereEmbeddings, EmbeddingFailure, EmbeddingSettings  # noqa: E402
from buddy_api.presentation_agent import (  # noqa: E402
    checked_selection,
    decision_passage,
    direct_current_options,
    options,
    topic_navigation_selection,
)
from buddy_api.presentation_candidates import topic_navigation_intent  # noqa: E402
from buddy_api.semantic_candidates import SemanticCandidates, documents  # noqa: E402

SAMPLE = 5  # Cohere arm: the first SAMPLE cases of each category (trial-key monthly limit).
DIRECT_ONLY = os.environ.get("DIRECT_ONLY") == "1"
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
DECKS = {
    "deck10": HERE / "inputs" / "deck10.json",
    "deck40": HERE / "inputs" / "deck40.json",
    "deck120": HERE / "inputs" / "deck120.json",
    "northwind": ROOT / "tests" / "fixtures" / "quality" / "northwind.json",
}
BASE = json.loads(
    (ROOT / "tests" / "fixtures" / "replay" / "development-v3.json").read_text(encoding="utf-8")
)["sessions"][0]["analysis"]
TEMPLATE = BASE["slides"][1]["actions"][0]
LAST_EMBED = 0.0


def analysis(deck):
    doc = json.loads(json.dumps(BASE))
    doc["slides"] = []
    texts = {}
    for slide in deck["slides"]:
        items = []
        for j, a in enumerate(slide["actions"]):
            item = json.loads(json.dumps(TEMPLATE))
            item["action"].update(
                instance_id=a["id"], type=a["type"], purpose=a["purpose"], slide_id=slide["id"]
            )
            item["action"]["params"]["region"] = {
                "x": 60.0 + 230 * (j % 4),
                "y": 80.0 + 180 * (j // 4),
                "width": 200.0,
                "height": 150.0,
            }
            items.append(item)
            texts[a["id"]] = a["text"]
        doc["slides"].append(
            {
                "slide_id": slide["id"],
                "summary": {"status": "available", "text": slide["summary"], "reason": None},
                "actions": items,
            }
        )
    result = AnalysisResult.model_validate(doc)
    for slide in result.slides:  # PowerPoint-style grounded text on each action.
        for item in slide.actions:
            object.__setattr__(item.action.params, "target_text", texts[item.action.instance_id])
    return result


class FakeDB:
    def __init__(self, vectors):
        self.vectors = vectors

    @asynccontextmanager
    async def sessions(self):
        yield self

    async def scalar(self, _statement):
        return SimpleNamespace(vectors=self.vectors)


def label(target, selection):
    if selection is not None and selection.search:
        return "search:" + selection.search
    if target.tool == "no_action":
        return "c0"
    if target.tool in {"next_slide", "previous_slide", "go_to_slide"}:
        return "slide@" + target.slide_id
    return target.action_id or target.tool


async def one(mode, case, result, semantic, jev, sem):
    source = SimpleNamespace(
        analysis=result, current=case["current"], focus="slide", focus_region=None
    )
    values = SimpleNamespace(
        segments=[SimpleNamespace(text=s) for s in case["segments"]],
        provisional=False,
        web_search=True,
    )
    row = {"mode": mode, "retrieval_ms": 0.0, "jev_ms": 0.0, "route": "jev"}
    async with sem:
        t0 = time.perf_counter()
        try:
            selection = None
            if mode == "direct":
                _c, targets, descriptions = direct_current_options(source)
            else:
                latest, recent = case["segments"][-1], " ".join(case["segments"])
                # A fresh owner per request: production allows one query per user at a time.
                candidates = await semantic.retrieve(
                    result, uuid4(), case["current"], latest, recent
                )
                row["retrieval_ms"] = (time.perf_counter() - t0) * 1000
                targets, descriptions = options(source, candidates)
                if topic_navigation_intent(latest):
                    selection = topic_navigation_selection(
                        targets, candidates, len(case["segments"]), semantic=True
                    )
                    if selection is not None:
                        row["route"] = "topic_fastpath"
            row["options"] = len(targets)
            if selection is None:
                t1 = time.perf_counter()
                selection = await jev.select(decision_passage(source, values, descriptions))
                row["jev_ms"] = (time.perf_counter() - t1) * 1000
            target = checked_selection(selection, targets, len(case["segments"]))
            row["got"] = label(target, selection)
            row["offered"] = case["expected"] in {
                "c0",
                *("slide@" + t.slide_id for t in targets if t.tool != "no_action"),
                *(t.action_id for t in targets if t.action_id),
            }
        except (AgentFailure, EmbeddingFailure) as exc:
            row["got"] = "error:" + exc.code
        except Exception as exc:  # noqa: BLE001 - provider/network failures count as errors
            row["got"] = "error:" + type(exc).__name__
        row["total_ms"] = (time.perf_counter() - t0) * 1000
    row["correct"] = row["got"] == case["expected"]
    return {**case, **row}


async def run_deck(name, jev, embeddings, lock):
    deck = json.loads(DECKS[name].read_text(encoding="utf-8"))
    result = analysis(deck)
    semantic = None
    if not DIRECT_ONLY:
        items = documents(result)
        vectors = []
        for start in range(0, len(items), 64):
            batch = [d.text for d in items[start : start + 64]]
            vectors.extend(await embeddings.embed(batch, "document"))
        semantic = SemanticCandidates(FakeDB([list(v) for v in vectors]), embeddings)

        async def embed(texts, kind):  # Skip the quota table; same provider call, paced.
            global LAST_EMBED
            async with lock:
                wait = LAST_EMBED + 0.75 - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                LAST_EMBED = time.monotonic()
            return await embeddings.embed(texts, "document" if kind == "document" else "query")

        semantic._embed = embed
    sem = asyncio.Semaphore(4)
    seen: dict[str, int] = {}
    jobs = []
    for case in deck["cases"]:
        jobs.append(one("direct", case, result, semantic, jev, sem))
        seen[case["category"]] = seen.get(case["category"], 0) + 1
        if seen[case["category"]] <= SAMPLE and not DIRECT_ONLY:
            # Mutates the shared case, so the direct row of a sampled case is marked too.
            case["sampled"] = True
            jobs.append(one("semantic", case, result, semantic, jev, sem))
    rows = await asyncio.gather(*jobs)
    out = HERE / "records" / f"results-{name}{SUFFIX}.json"
    out.write_text(
        json.dumps({"slides": len(deck["slides"]), "rows": rows}, indent=1),
        encoding="utf-8",
        newline="\n",
    )
    for mode in ("direct", "semantic"):
        mine = [r for r in rows if r["mode"] == mode]
        print(f"{name} {mode:8s} {sum(r['correct'] for r in mine)}/{len(mine)}", flush=True)


def cohere_key():
    key = os.environ.get("COHERE_API_KEY", "").strip()
    if key:
        return key
    import boto3

    session = boto3.Session(
        profile_name=os.environ.get("COHERE_AWS_PROFILE", "buddy-staging-tools"),
        region_name="eu-central-1",
    )
    secret = session.client("secretsmanager").get_secret_value(
        SecretId="buddy-staging/embeddings/cohere"
    )
    return secret["SecretString"].strip()


async def main(names):
    jev = JevDecisionProvider(os.environ["TYPESAFE_API_KEY"], deadline=3.0)
    embeddings = None if DIRECT_ONLY else CohereEmbeddings(EmbeddingSettings(cohere_key()))
    lock = asyncio.Lock()
    try:
        for name in names:
            await run_deck(name, jev, embeddings, lock)
    finally:
        await jev.aclose()


if __name__ == "__main__":
    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY is not set.")
    asyncio.run(main(sys.argv[1:] or list(DECKS)))
