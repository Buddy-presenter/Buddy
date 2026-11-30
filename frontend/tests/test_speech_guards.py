"""Mid-sentence guards (#270): wait for the end only when the meaning can still flip."""

import json
from pathlib import Path

import pytest

from buddy_desktop.speech_guards import wait_for_end

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "text,reason",
    [
        ("What do you think our NPS is", "question"),
        ("How many new hires do you think we made", "question"),
        ("Can anyone guess how much revenue grew", "question"),
        ("Does anyone know what NPS actually measures", "question"),
        ("Is our margin where it should be", "question"),
        ("Someone asked whether growth will continue", "question"),
        ("Costs will be covered on the next slide so hold that thought", "preview"),
        ("The Q4 numbers are coming up next but first a few words", "preview"),
        ("We'll go to the next slide in a minute", "preview"),
        ("I won't zoom into the goals", "hedge"),
        ("Don't highlight the total just yet", "hedge"),
        ("If we had more time I would show the cost table", "hedge"),
        ("Before we go to the next slide I want to thank everyone", "hedge"),
        ("As I said earlier we hired fourteen people", "recall"),
        ("Two years ago our costs were much higher", "recall"),
    ],
)
def test_sentences_whose_end_can_flip_the_meaning_wait(text, reason):
    assert wait_for_end(text) == reason


@pytest.mark.parametrize(
    "text",
    [
        "Can you highlight the total number of new hires",
        "Could you zoom in on the revenue chart",
        "Can you make the goals bigger",
        "We go to the next slide",
        "Next slide, if you would",
        "If you look at the new hires box you can see where people joined",
        "First up, let's talk about the team",
        "Zoom into the table so everyone can read it",
        "Our margin improved to thirty one percent",
        "Let's go back to the agenda",
    ],
)
def test_ordinary_commands_and_statements_act_at_once(text):
    assert wait_for_end(text) is None


def test_labelled_sets_commands_rarely_wait_and_risky_sentences_always_do():
    northwind = json.loads((ROOT / "tests/fixtures/quality/northwind.json").read_text("utf-8"))
    cases = [c for c in northwind["cases"] if len(c["segments"]) == 1]
    commands = [c["segments"][0] for c in cases if c["expected"] != "c0"]
    risky = [c["segments"][0] for c in cases if c["category"] == "stay_negated_question_recall"]
    waiting = [text for text in commands if wait_for_end(text)]
    # A guard on a command only delays it to the end of its sentence; keep that rare.
    assert len(waiting) <= len(commands) * 0.03, waiting
    assert all(wait_for_end(text) for text in risky), [t for t in risky if not wait_for_end(t)]
