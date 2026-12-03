"""Live provider cost and end-to-end latency metrics (#296)."""

import json

import pytest
from pydantic import ValidationError

from buddy_api.observability import (
    converse_usage,
    emit_live_metric,
    emit_usage,
    visual_qa_metric,
)
from buddy_api.presentation_sessions import TimingReport
from buddy_api.pricing import PRICES, estimated_cost_usd


def events(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


def test_every_price_is_dated_and_sourced():
    for name, price in PRICES.items():
        assert price.checked and price.source.startswith("https://"), name


def test_estimated_cost_uses_tokens_and_audio_minutes():
    assert estimated_cost_usd("jev", input_tokens=1_000_000, output_tokens=5_000) == pytest.approx(
        0.042
    )
    assert estimated_cost_usd("deepgram", audio_seconds=120) == pytest.approx(2 * 0.0077)
    assert estimated_cost_usd("unknown", input_tokens=10) == 0


def test_usage_event_is_numbers_and_one_provider_label(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    emit_usage("cohere_chat", input_tokens=1000, output_tokens=200)
    emit_usage("deepgram", audio_seconds=30.5)
    emit_usage("not_a_provider", input_tokens=5)
    chat, speech = events(capsys)
    assert chat["Provider"] == "cohere_chat" and chat["Calls"] == 1
    assert chat["CostMicroUsd"] == pytest.approx((1000 * 2.5 + 200 * 10) / 1_000_000 * 1e6)
    assert speech["AudioSeconds"] == 30.5 and speech["InputTokens"] == 0
    assert chat["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "Buddy/Cost"
    assert set(chat) == {
        "Environment",
        "Provider",
        "Calls",
        "InputTokens",
        "OutputTokens",
        "AudioSeconds",
        "CostMicroUsd",
        "_aws",
    }


def test_bad_usage_values_count_as_zero(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    emit_usage("jev", input_tokens="many", output_tokens=-3, audio_seconds=float("nan"))
    (event,) = events(capsys)
    assert event["InputTokens"] == event["OutputTokens"] == 0 and event["CostMicroUsd"] == 0


def test_end_to_end_and_session_outcomes_are_allowlisted(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    emit_live_metric(feature="end_to_end", outcome="local_mini", duration_ms=420)
    emit_live_metric(feature="end_to_end", outcome="model_window", duration_ms=1300)
    emit_live_metric(feature="session", outcome="started")
    local, model, session = events(capsys)
    assert (local["Outcome"], local["DurationMs"]) == ("local_mini", 420)
    assert model["Outcome"] == "model_window" and session["Outcome"] == "started"


@pytest.mark.parametrize(
    "sample",
    [
        {"path": "cloud", "view": "window", "capture_to_drawn_ms": 10},
        {"path": "local", "view": "tv", "capture_to_drawn_ms": 10},
        {"path": "local", "view": "window", "capture_to_drawn_ms": 999_999},
        {"path": "local", "view": "window", "capture_to_drawn_ms": 10, "text": "next slide"},
    ],
)
def test_timing_reports_carry_only_bounded_numbers_and_labels(sample):
    with pytest.raises(ValidationError):
        TimingReport.model_validate({"samples": [sample]})
    with pytest.raises(ValidationError):
        TimingReport.model_validate({"samples": []})


def test_visual_qa_records_verdicts_times_and_judge_tokens(capsys, monkeypatch):
    # #302: the analysis path's visual QA is measured like the live path.
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    visual_qa_metric("visual_judgement", "rejected", 2100.5)
    visual_qa_metric("visual_check", "success", 61000)
    tokens = converse_usage({"usage": {"inputTokens": 3200, "outputTokens": 180}})
    emit_usage("bedrock_visual_qa", input_tokens=tokens[0], output_tokens=tokens[1])
    count, duration, check_count, check_duration, usage = events(capsys)
    assert count["_aws"]["CloudWatchMetrics"][0]["Dimensions"][0] == [
        "Environment",
        "Service",
        "Stage",
        "Outcome",
    ]
    assert (count["Stage"], count["Outcome"], count["StageOutcome"]) == (
        "visual_judgement",
        "rejected",
        1,
    )
    assert duration["DurationMs"] == 2100.5 and check_duration["Stage"] == "visual_check"
    assert usage["Provider"] == "bedrock_visual_qa"
    assert usage["CostMicroUsd"] == pytest.approx((3200 * 3.30 + 180 * 16.50) / 1_000_000 * 1e6)
    assert converse_usage({"usage": "odd"}) == (0, 0) and converse_usage(None) == (0, 0)


@pytest.mark.parametrize("stage", ["pptx_metadata.v1", "pptx_analysis.v1", "pptx_inspection"])
def test_powerpoint_processing_stages_are_recorded(capsys, monkeypatch, stage):
    # #302: these stages used to be dropped, hiding PowerPoint analysis from the dashboard.
    from buddy_api.observability import emit_metric

    emit_metric(
        environment="staging",
        service="worker",
        stage=stage,
        outcome="success",
        metric="DurationMs",
        value=1200,
    )
    (event,) = events(capsys)
    assert event["Stage"] == stage and event["DurationMs"] == 1200
