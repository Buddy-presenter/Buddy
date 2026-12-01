"""Continuous listening (#270): old vs new decision-check scheduling on run-on speech.

Each utterance is one long sentence with a command in the middle and no pause. Words arrive
at a normal speaking pace (0.4 s per word) as one growing interim segment, exactly as the
speech recognizer delivers them. A fake Jev takes 0.8 s per answer. We measure, per
utterance, how long after the command's last word Buddy first sends a check that contains
the command, and whether that happens before the sentence ends at all.

"old" reproduces the previous rules (3 checks per sentence, any growth, one check in flight);
"new" is the shipped loop (re-check every ~2 new words, two checks in flight).

Usage (offline: a fake Jev, no provider calls, about 8 minutes):
  python evaluation/continuous-listening/simulate.py [old] [new]
Writes records/RESULTS<suffix>.json and per-utterance records/simulation_rows<suffix>.json
(RESULTS_SUFFIX defaults to "-rerun"). Timings come from real Qt timers and vary slightly.
"""

import json
import os
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "frontend" / "src"), str(ROOT / "shared" / "src")]
SUFFIX = os.environ.get("RESULTS_SUFFIX", "-rerun")
from frontend.tests.test_agent import inputs  # noqa: E402

import buddy_desktop.agent_loop as loop_module  # noqa: E402
from buddy_desktop.agent_loop import AgentLoop  # noqa: E402

WORD_S = 0.4
JEV_S = 0.8
COMMANDS = [
    "let's zoom into the regional table",
    "highlight the twelve percent growth",
    "go to the next slide",
    "remove the highlight",
    "zoom out to the full slide",
    "show the customer churn chart",
    "go back to the previous slide",
    "highlight the operating costs line",
    "let's look at the north region figures",
    "move on to the next steps slide",
]
LEADS = [
    "so as you can see here the results this quarter were stronger than we expected and",
    "now before we go further I want to make sure everyone understands the context so",
]
TAILS = [
    "while I walk you through what these numbers actually mean for the business",
    "because that is where most of the change happened over the last few months",
]
UTTERANCES = [
    f"{lead} {cmd} {tail}" for cmd in COMMANDS for lead, tail in zip(LEADS, TAILS, strict=True)
]


class Jev:
    def __init__(self):
        self.calls = []  # (sent_at, text)

    def prepare(self, access, session):
        pass

    def propose(self, access, session, context, *, current_context):
        self.calls.append((time.monotonic(), context.decision_segments[-1].text))
        time.sleep(JEV_S)
        return {"target": {"tool": "no_action"}}


def run(utterance: str, mode: str) -> dict:
    if mode == "old":
        loop_module.MAX_PARTIAL_CHECKS, loop_module.PARTIAL_GROWTH_CHARS = 3, 1
        capacity = 1
    else:
        loop_module.MAX_PARTIAL_CHECKS, loop_module.PARTIAL_GROWTH_CHARS = 60, 10
        capacity = 2
    loop_module.DECISION_CAPACITY = capacity
    session, final = inputs()
    segment = replace(final.segments[0], final=False, text="", stable_text="")
    current = [replace(final, segments=(segment,))]
    jev = Jev()
    agent = AgentLoop(jev, current_context=lambda: current[0])
    agent._prepared_for = session.id
    agent.set_enabled(True)
    words = utterance.split()
    command = next(c for c in COMMANDS if c in utterance)
    command_end_word = len(utterance[: utterance.index(command) + len(command)].split())
    command_done_at = None
    for count in range(1, len(words) + 1):
        text = " ".join(words[:count])
        now_ns = time.monotonic_ns()
        current[0] = replace(
            current[0],
            observed_ns=now_ns,
            segments=(
                replace(
                    segment, sequence=count, text=text, stable_text=text, capture_end_ns=now_ns
                ),
            ),
        )
        if count == command_end_word:
            command_done_at = time.monotonic()
        agent.update("token", session, current[0])
        pause = QEventLoop()
        QTimer.singleShot(int(WORD_S * 1000), pause.quit)
        pause.exec()
    sentence_end = time.monotonic()
    wait = QEventLoop()
    QTimer.singleShot(int(JEV_S * 1000) + 300, wait.quit)
    wait.exec()
    agent.wait_for_shutdown()
    hits = [at for at, text in jev.calls if command in text and at <= sentence_end]
    return {
        "checks": len(jev.calls),
        "caught_before_sentence_end": bool(hits),
        "delay_s": round(hits[0] - command_done_at, 2) if hits else None,
    }


def main():
    QCoreApplication.instance() or QCoreApplication(sys.argv)
    report, records = {}, {}
    for mode in sys.argv[1:] or ("old", "new"):
        rows = [{"utterance": u, **run(u, mode)} for u in UTTERANCES]
        records[mode] = rows
        delays = [r["delay_s"] for r in rows if r["delay_s"] is not None]
        report[mode] = {
            "utterances": len(rows),
            "command_checked_before_sentence_end": sum(
                r["caught_before_sentence_end"] for r in rows
            ),
            "median_delay_s": round(statistics.median(delays), 2) if delays else None,
            "max_delay_s": max(delays) if delays else None,
            "checks_per_utterance": round(statistics.mean(r["checks"] for r in rows), 1),
        }
        print(mode, report[mode], flush=True)
    out = HERE / "records" / f"RESULTS{SUFFIX}.json"
    old = json.loads(out.read_text()) if out.exists() else {}
    out.write_text(json.dumps({**old, **report}, indent=1), encoding="utf-8", newline="\n")
    rows_out = HERE / "records" / f"simulation_rows{SUFFIX}.json"
    old = json.loads(rows_out.read_text()) if rows_out.exists() else {}
    rows_out.write_text(json.dumps({**old, **records}, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
