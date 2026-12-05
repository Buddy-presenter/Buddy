"""Privacy-safe CloudWatch Embedded Metric Format events for Buddy operations."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections.abc import Mapping
from typing import Literal

from buddy_api.pricing import PRICES, estimated_cost_usd

_ENVIRONMENTS = {"development", "test", "staging", "production"}
_SERVICES = {"api", "worker"}
_STAGES = {
    "upload",
    "pdf_metadata.v1",
    "pdf_analysis.v1",
    "pdf_render",
    "validation",
    "provider",
    "grounding",
    # PowerPoint processing (#302): these stages were missing, so every PowerPoint metric was
    # silently dropped and PowerPoint analysis never appeared on the dashboard.
    "pptx_metadata.v1",
    "pptx_analysis.v1",
    "pptx_inspection",
    # Visual QA (#302): one judgement of a before/after screenshot pair, and one whole check
    # of an action (up to three judged attempts) from start to its published result.
    "visual_judgement",
    "visual_check",
}
_OUTCOMES = {"success", "rejected", "failed", "retry", "dead_letter"}
_METRICS = {
    "UploadRequest": "Count",
    "JobAttempt": "Count",
    "JobOutcome": "Count",
    "StageOutcome": "Count",
    "DurationMs": "Milliseconds",
    "InputTokens": "Count",
    "OutputTokens": "Count",
}
_OPAQUE_ID = re.compile(r"^[0-9a-fA-F-]{36}$")


def emit_metric(
    *,
    environment: str,
    service: Literal["api", "worker"],
    stage: str,
    outcome: str,
    metric: str,
    value: int | float = 1,
    correlation_ids: Mapping[str, str] | None = None,
    analysis_version: int | None = None,
) -> None:
    """Emit one EMF datapoint with bounded dimensions and optional opaque correlation."""
    if (
        environment not in _ENVIRONMENTS
        or service not in _SERVICES
        or stage not in _STAGES
        or outcome not in _OUTCOMES
        or metric not in _METRICS
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or (
            correlation_ids is not None
            and any(
                key not in {"request_id", "job_id", "deck_id", "source_revision", "analysis_id"}
                or not isinstance(identifier, str)
                or not _OPAQUE_ID.fullmatch(identifier)
                for key, identifier in correlation_ids.items()
            )
        )
        or (
            analysis_version is not None
            and (
                isinstance(analysis_version, bool)
                or not isinstance(analysis_version, int)
                or analysis_version < 1
            )
        )
    ):
        return

    document: dict[str, object] = {
        "_aws": {
            "Timestamp": time.time_ns() // 1_000_000,
            "CloudWatchMetrics": [
                {
                    "Namespace": "Buddy/Operational",
                    "Dimensions": [
                        ["Environment", "Service", "Stage", "Outcome"],
                        ["Environment", "Service", "Outcome"],
                        ["Environment", "Service"],
                    ],
                    "Metrics": [
                        {"Name": metric, "Unit": _METRICS[metric]},
                    ],
                }
            ],
        },
        "Environment": environment,
        "Service": service,
        "Stage": stage,
        "Outcome": outcome,
        metric: value,
    }
    if correlation_ids:
        document.update(correlation_ids)
    if analysis_version is not None:
        document["analysis_version"] = analysis_version
    # EMF must be a raw JSON log event; Python's default logging formatter prefixes it.
    try:
        sys.stdout.write(json.dumps(document, separators=(",", ":"), allow_nan=False) + "\n")
        sys.stdout.flush()
    except OSError:
        # Telemetry must never fail an upload or consume a worker attempt.
        return


# Live presenting path (#263): decisions, web search, speech and slide images. A separate
# namespace keeps upload/analysis dashboards (#39) unchanged. Dimensions are bounded
# allowlists; no speech, slide text, identifiers or provider messages ever reach a metric.
# Where a slide action came from (decided on the device or by the server's model) and where
# the presenter watched it (the main window or Buddy Mini): one bounded label each (#296).
END_TO_END_OUTCOMES = frozenset(
    f"{path}_{view}" for path in ("local", "model") for view in ("window", "mini")
)
_LIVE_FEATURES = {"decision", "search", "speech", "slide_image", "session", "end_to_end"}
_LIVE_OUTCOMES = {
    # decisions
    "action",
    "stay",
    "navigation",
    "search",
    "panel",
    "uncertain",
    "explicit",
    "topic",
    "correction",
    "disabled",
    "paced",
    "busy",
    "budget",
    "deadline",
    "rate_limited",
    "provider_unavailable",
    "invalid_output",
    "candidates_unavailable",
    "stale",
    # search
    "success",
    "no_results",
    "search_unavailable",
    "answer_unavailable",
    "budget_exhausted",
    # speech
    "closed",
    "stream_busy",
    "speech_unconfigured",
    "invalid_configuration",
    "unsupported_language",
    "provider_rate_limited",
    "provider_configuration",
    "connection_lost",
    "speech_unavailable",
    "session_error",
    # slide images
    "stored",
    "rejected",
    "session_ended",
    # presentation sessions (#296)
    "started",
    # end-to-end speech-to-slide timing reported by the desktop: path and view (#296)
    *END_TO_END_OUTCOMES,
    # fallback for anything new
    "other",
}
_LIVE_PHASES = {
    "session",
    "admission",
    "quota_reservation",
    "retrieval",
    "navigation",
    "topic_navigation",
    "selection",
    "validation",
}


def live_outcome(value: str) -> str:
    """Map a code to a bounded outcome label; unknown codes become "other"."""
    if value.startswith("session_"):
        return "session_error"
    return value if value in _LIVE_OUTCOMES else "other"


def emit_live_metric(
    *,
    feature: str,
    outcome: str,
    duration_ms: float | None = None,
    phases: Mapping[str, int | float] | None = None,
) -> None:
    """One EMF event: a count, an optional duration, and optional per-phase durations."""
    environment = os.environ.get("BUDDY_ENVIRONMENT", "development")
    if environment not in _ENVIRONMENTS or feature not in _LIVE_FEATURES:
        return
    outcome = live_outcome(outcome)
    metrics: list[dict[str, str]] = [{"Name": "Count", "Unit": "Count"}]
    document: dict[str, object] = {
        "Environment": environment,
        "Feature": feature,
        "Outcome": outcome,
        "Count": 1,
    }
    if (
        duration_ms is not None
        and not isinstance(duration_ms, bool)
        and math.isfinite(duration_ms)
        and duration_ms >= 0
    ):
        metrics.append({"Name": "DurationMs", "Unit": "Milliseconds"})
        document["DurationMs"] = round(float(duration_ms), 1)
    for phase, value in (phases or {}).items():
        if (
            phase in _LIVE_PHASES
            and not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            and value >= 0
        ):
            name = "Phase_" + phase + "_Ms"
            metrics.append({"Name": name, "Unit": "Milliseconds"})
            document[name] = round(float(value), 1)
    document["_aws"] = {
        "Timestamp": time.time_ns() // 1_000_000,
        "CloudWatchMetrics": [
            {
                "Namespace": "Buddy/Live",
                "Dimensions": [
                    ["Environment", "Feature", "Outcome"],
                    ["Environment", "Feature"],
                ],
                "Metrics": metrics,
            }
        ],
    }
    try:
        sys.stdout.write(json.dumps(document, separators=(",", ":"), allow_nan=False) + "\n")
        sys.stdout.flush()
    except OSError:
        return  # Telemetry never fails a live request.


# Provider usage and estimated cost (#296): one EMF event per paid provider call, with the
# provider as the only label. Token and audio counts only; never prompts or responses.
USAGE_PROVIDERS = frozenset(PRICES)


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def visual_qa_metric(stage: str, outcome: str, duration_ms: float) -> None:
    """A visual QA count and duration on the API (#302); content-free like every metric."""
    environment = os.environ.get("BUDDY_ENVIRONMENT", "development")
    for metric, value in (("StageOutcome", 1), ("DurationMs", duration_ms)):
        emit_metric(
            environment=environment,
            service="api",
            stage=stage,
            outcome=outcome,
            metric=metric,
            value=value,
        )


def converse_usage(response: object) -> tuple[object, object]:
    """Input and output tokens from a Bedrock Converse response, if it reports them."""
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(usage, dict):
        return 0, 0
    return usage.get("inputTokens", 0), usage.get("outputTokens", 0)


def emit_usage(
    provider: str,
    *,
    input_tokens: object = 0,
    output_tokens: object = 0,
    audio_seconds: object = 0.0,
) -> None:
    """Record one provider call's usage and its estimated list-price cost in USD."""
    environment = os.environ.get("BUDDY_ENVIRONMENT", "development")
    if environment not in _ENVIRONMENTS or provider not in USAGE_PROVIDERS:
        return
    tokens_in, tokens_out = _count(input_tokens), _count(output_tokens)
    seconds = (
        float(audio_seconds)
        if isinstance(audio_seconds, (int, float))
        and not isinstance(audio_seconds, bool)
        and math.isfinite(audio_seconds)
        and audio_seconds >= 0
        else 0.0
    )
    from buddy_api.provider_keys import personal_billing

    personal = personal_billing(provider)
    cost = estimated_cost_usd(
        provider, input_tokens=tokens_in, output_tokens=tokens_out, audio_seconds=seconds
    )
    document: dict[str, object] = {
        "Environment": environment,
        "Provider": provider,
        "Calls": 1,
        "InputTokens": tokens_in,
        "OutputTokens": tokens_out,
        "AudioSeconds": round(seconds, 2),
        # Micro-dollars keep small per-call costs exact in CloudWatch sums.
        "CostMicroUsd": 0 if personal else round(cost * 1_000_000, 3),
        "CredentialMode": "personal" if personal else "managed",
        "_aws": {
            "Timestamp": time.time_ns() // 1_000_000,
            "CloudWatchMetrics": [
                {
                    "Namespace": "Buddy/Cost",
                    "Dimensions": [["Environment", "Provider"], ["Environment"]],
                    "Metrics": [
                        {"Name": "Calls", "Unit": "Count"},
                        {"Name": "InputTokens", "Unit": "Count"},
                        {"Name": "OutputTokens", "Unit": "Count"},
                        {"Name": "AudioSeconds", "Unit": "Seconds"},
                        {"Name": "CostMicroUsd", "Unit": "None"},
                    ],
                }
            ],
        },
    }
    try:
        sys.stdout.write(json.dumps(document, separators=(",", ":"), allow_nan=False) + "\n")
        sys.stdout.flush()
    except OSError:
        return  # Telemetry never fails a request or a job.
