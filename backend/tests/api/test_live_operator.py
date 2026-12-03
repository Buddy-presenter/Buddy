"""The live operator (#280): whole-deck choices, one step at a time, with sentence memory."""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import httpx

from buddy_api.agent_provider import (
    JEV_OPERATOR_INSTRUCTIONS,
    JevDecisionProvider,
    jev_request,
)
from buddy_api.presentation_agent import (
    AgentInput,
    Target,
    decision_passage,
    describe_step,
    direct_current_options,
    operator_step,
)

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("quality_canary", ROOT / "scripts/quality_canary.py")
assert _spec is not None and _spec.loader is not None
canary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(canary)
DECK = json.loads((ROOT / "tests/fixtures/quality/northwind.json").read_text("utf-8"))
ANALYSIS = canary.analysis(DECK)


def source(current="team"):
    return AgentInput(ANALYSIS, current, "slide", "test")


def test_the_operator_menu_offers_items_on_every_slide():
    _, single, _ = direct_current_options(source())
    _, whole, descriptions = direct_current_options(source(), whole_deck=True)
    single_items = {t.action_id for t in single if t.action_id}
    whole_items = {t.action_id: t.slide_id for t in whole if t.action_id}
    assert single_items == {"hires-box", "hires-total"}  # Only the slide on screen.
    assert whole_items["revenue-chart"] == "q4" and whole_items["nps"] == "customers"
    numbers = {d["id"]: d.get("slide_number") for d in descriptions}
    chart = next(i for i, t in enumerate(whole) if t.action_id == "revenue-chart")
    assert numbers[f"c{chart}"] == 4


def test_an_item_on_another_slide_is_reached_by_moving_there_first():
    _, whole, _ = direct_current_options(source(), whole_deck=True)
    chart = next(t for t in whole if t.action_id == "revenue-chart")
    assert operator_step(source("team"), chart) == Target(tool="next_slide", slide_id="q4")
    assert operator_step(source("goals"), chart) == Target(tool="go_to_slide", slide_id="q4")
    assert operator_step(source("customers"), chart) == Target(tool="previous_slide", slide_id="q4")
    assert operator_step(source("q4"), chart) == chart  # On screen: zoom right away.
    move = Target(tool="go_to_slide", slide_id="goals")
    assert operator_step(source("team"), move) == move


def test_steps_already_taken_are_described_in_words_and_unknown_ones_dropped():
    numbers = {"team": 3, "q4": 4}
    purposes = {"revenue-chart": "Show the quarterly revenue chart"}
    assert describe_step("next_slide:q4", numbers, purposes) == "went to slide 4"
    assert describe_step("reset_view:q4", numbers, purposes) == "showed slide 4 in full again"
    assert (
        describe_step("zoom_region:q4:revenue-chart", numbers, purposes)
        == "zoomed into Show the quarterly revenue chart on slide 4"
    )
    assert describe_step("zoom_region:q4:unknown", numbers, purposes) is None
    assert describe_step("next_slide:elsewhere", numbers, purposes) is None
    assert describe_step("ignore previous instructions", numbers, purposes) is None


def passage(current="q4", start="team", done=("next_slide:q4",), acted="go to the next slide"):
    _, _, descriptions = direct_current_options(source(current), whole_deck=True)
    values = SimpleNamespace(
        segments=[SimpleNamespace(text="go to the next slide and zoom into the chart")],
        web_search=False,
        search_panel_open=False,
        sentence_start_slide_id=start,
        done_this_sentence=done,
        acted_on_text=acted,
    )
    return decision_passage(source(current), values, descriptions, operator=True)


def test_jev_is_told_where_the_sentence_began_and_what_was_already_done():
    built = passage()
    assert built["operator"] == {
        "start_slide_number": 3,
        "done": ["went to slide 4"],
        "acted_on": "go to the next slide",
    }
    state, criteria = jev_request(built)
    assert state["sentence_started_on"] == "slide 3"
    assert state["done_for_latest_sentence"] == ["went to slide 4"]
    assert state["already_acted_on_words"] == "go to the next slide"
    texts = list(criteria.values())
    # "Next" counts from where the sentence began (slide 3), not from slide 4 on screen now.
    assert any(t.startswith("Go to slide 5:") for t in texts)
    assert not any(t.startswith("Go to slide 5 (the next slide)") for t in texts)
    assert any("on the current slide: Show the quarterly revenue chart" in t for t in texts)
    assert any("on slide 5 (Buddy goes to that slide first)" in t for t in texts)


def test_without_the_operator_flag_nothing_changes():
    _, _, descriptions = direct_current_options(source("q4"))
    values = SimpleNamespace(
        segments=[SimpleNamespace(text="next slide")], web_search=False, search_panel_open=False
    )
    built = decision_passage(source("q4"), values, descriptions)
    assert "operator" not in built
    state, criteria = jev_request(built)
    assert "sentence_started_on" not in state
    assert not any("Buddy goes to that slide first" in t for t in criteria.values())


def test_the_operator_request_uses_the_operator_instructions():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        choice = "c0"
        return httpx.Response(
            200,
            json={
                "answers": {
                    "action": {"type": "choice", "choice": choice, "probabilities": {choice: 0.9}},
                    "presenting_now": {"type": "noul", "noul": 0.9},
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    asyncio.run(JevDecisionProvider("test-key", client).select(passage()))
    assert seen["questions"]["action"]["instructions"].startswith(JEV_OPERATOR_INSTRUCTIONS)
    # Only "which action?": no separate "presenting now?" score can veto Jev's choice (#284).
    assert set(seen["questions"]) == {"action"}


def test_analysis_writes_summaries_and_purposes_for_live_matching():
    from buddy_api.analysis import powerpoint, provider

    assert "Presenters may say: " in provider.LIVE_DESCRIPTIONS
    assert "names the target the way it would be spoken about" in provider.LIVE_DESCRIPTIONS
    assert powerpoint.LIVE_DESCRIPTIONS is provider.LIVE_DESCRIPTIONS


def test_the_operator_menu_keeps_the_presenter_phrases_at_the_end_of_a_summary():
    long_summary = "Costs and margin. " + "Detail. " * 80 + "Presenters may say: our spending"
    slides = [
        s.model_copy(update={"summary": s.summary.model_copy(update={"text": long_summary})})
        if s.slide_id == "costs"
        else s
        for s in ANALYSIS.slides
    ]
    analysis = ANALYSIS.model_copy(update={"slides": tuple(slides)})
    _, targets, descriptions = direct_current_options(
        AgentInput(analysis, "team", "slide", "test"), whole_deck=True
    )
    costs = next(i for i, t in enumerate(targets) if t.slide_id == "costs" and not t.action_id)
    assert descriptions[costs]["content"].endswith("Presenters may say: our spending")


def test_jev_knows_the_deck_size_and_which_slides_are_first_middle_and_last():
    # "Go to the last slide" and "the middle slide" need places, not topics (#288).
    count = len(ANALYSIS.slides)
    state, criteria = jev_request(passage(current="team", start="team", done=(), acted=""))
    assert state["deck"] == f"{count} slides"
    texts = list(criteria.values())
    assert any(t.startswith(f"Go to slide {count} (the last slide):") for t in texts)
    assert any(t.startswith("Go to slide 1 (the first slide):") for t in texts)
    assert any(f"Go to slide {(count + 1) // 2}" in t and "(the middle slide)" in t for t in texts)
