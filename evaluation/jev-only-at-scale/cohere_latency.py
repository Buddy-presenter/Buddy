"""Real Cohere query-embedding latency, one request at a time like the app.

The Cohere-arm totals in run.py include a 0.75 s pacing wait for the trial key, so they are not
real latency. This measures the embedding call alone on the first 30 deck40 cases.

Usage (paid provider calls): python evaluation/jev-only-at-scale/cohere_latency.py
Writes records/cohere_latency.json (aggregate only; per-request times are not kept).
"""

import asyncio
import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "shared" / "src")]

from buddy_api.embeddings import CohereEmbeddings, EmbeddingSettings  # noqa: E402
from buddy_api.semantic_candidates import combined_context  # noqa: E402

_spec = importlib.util.spec_from_file_location("jev_only_run", HERE / "run.py")
_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_run)
cohere_key = _run.cohere_key


async def main():
    cases = json.loads((HERE / "inputs" / "deck40.json").read_text(encoding="utf-8"))["cases"]
    embeddings = CohereEmbeddings(EmbeddingSettings(cohere_key()))
    ms = []
    for case in cases[:30]:
        texts = [combined_context(" ".join(case["segments"]))]
        if case["segments"][-1] != texts[0]:
            texts.append(combined_context(case["segments"][-1]))
        started = time.perf_counter()
        await embeddings.embed(texts, "query")
        ms.append((time.perf_counter() - started) * 1000)
        await asyncio.sleep(0.7)
    ms.sort()
    out = {
        "n": len(ms),
        "mean_ms": round(statistics.fmean(ms), 1),
        "p50_ms": round(ms[len(ms) // 2], 1),
        "p95_ms": round(ms[int(len(ms) * 0.95)], 1),
        "max_ms": round(ms[-1], 1),
    }
    print(out)
    (HERE / "records" / "cohere_latency.json").write_text(
        json.dumps(out, indent=1), encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    asyncio.run(main())
