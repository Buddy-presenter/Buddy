"""Optional Langfuse decision traces (#263): content-free and never in the way."""

import asyncio
import json
from uuid import uuid4

import httpx

from buddy_api.decision_tracing import DecisionTracer


def test_off_without_keys_or_with_an_insecure_host(monkeypatch):
    monkeypatch.delenv("BUDDY_LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("BUDDY_LANGFUSE_SECRET_KEY", raising=False)
    assert DecisionTracer.from_environment() is None
    monkeypatch.setenv("BUDDY_LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("BUDDY_LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("BUDDY_LANGFUSE_HOST", "http://langfuse.example")
    assert DecisionTracer.from_environment() is None


def test_a_decision_becomes_one_content_free_trace(monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    seen = []

    def handler(request):
        seen.append((request.url, request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"name": "otel-ingestion-job"})

    async def scenario():
        tracer = DecisionTracer(
            "pk",
            "sk",
            "https://langfuse.example",
            httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        decision_id = uuid4()
        tracer.record(
            {
                "decision_id": decision_id,
                "session_id": uuid4(),
                "outcome": "action",
                "tool": "zoom_region",
                "reason": "topic",
                "decision_source": "model",
                "model": "jev-1.14.0",
                "confidence": 0.91,
                "elapsed_ms": 240,
                "phase_timings_ms": {"selection": 160},
                "segments": ["Revenue came in at 48 million"],  # must never be sent
            }
        )
        await tracer.aclose()
        return decision_id

    decision_id = asyncio.run(scenario())
    ((url, auth, body),) = seen
    # Langfuse's v3 ingestion stopped accepting traces on 16 Nov 2026: OTLP/JSON instead.
    assert str(url) == "https://langfuse.example/api/public/otel/v1/traces"
    assert auth.startswith("Basic ")
    resource = body["resourceSpans"][0]
    span = resource["scopeSpans"][0]["spans"][0]
    assert span["traceId"] == decision_id.hex and span["name"] == "live-decision"
    attributes = {a["key"]: a["value"] for a in span["attributes"]}
    assert attributes["langfuse.observation.metadata.model"]["stringValue"] == '"jev-1.14.0"'
    assert {"key": "deployment.environment", "value": {"stringValue": "staging"}} in resource[
        "resource"
    ]["attributes"]
    assert "Revenue" not in json.dumps(body)


def test_failures_and_overload_never_raise():
    def handler(request):
        raise httpx.ConnectError("down")

    async def scenario():
        tracer = DecisionTracer(
            "pk", "sk", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )
        for _ in range(200):
            tracer.record({"decision_id": uuid4()})
        assert len(tracer.pending) <= 64
        await tracer.aclose()

    asyncio.run(scenario())
