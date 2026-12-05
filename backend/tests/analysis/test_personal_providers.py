"""Personal transports preserve existing PDF/PPTX analysis and Visual QA contracts."""

import asyncio
import base64
import json
from uuid import uuid4

import httpx
import pytest
from backend.tests.analysis.test_provider import DECK_ID, PDF, Opener, inputs, response_for
from backend.tests.support.powerpoint import manifest, output, source

from buddy_api.analysis.powerpoint import PowerPointProvider
from buddy_api.analysis.provider import BedrockProvider, ProviderFailure
from buddy_api.anthropic_transport import AnthropicConverse, anthropic_request
from buddy_api.provider_keys import PersonalKeys, personal_billing, selected_key


class Keys(PersonalKeys):
    async def get(self, owner, provider):
        return "personal-test-key"


def test_native_request_preserves_all_model_controls_and_prompt():
    body = {
        "anthropic_version": "bedrock-2023-05-31",
        "temperature": 0,
        "messages": [{"role": "user", "content": [{"type": "text", "text": "same prompt"}]}],
        "max_tokens": 64000,
        "output_config": {"format": {"type": "json_schema", "schema": {}}},
    }
    endpoint, raw, headers = anthropic_request(
        json.dumps(body).encode(), "eu.anthropic.claude-sonnet-4-6", "personal"
    )
    expected = {**body, "model": "claude-sonnet-4-6"}
    del expected["anthropic_version"]
    assert json.loads(raw) == expected
    assert endpoint == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "personal" and "Authorization" not in headers


@pytest.mark.parametrize("source_format", ["pdf", "pptx"])
def test_personal_analysis_uses_same_output_parser_and_owner_scope(source_format, monkeypatch):
    def no_aws():
        pytest.fail("Personal API path requested AWS credentials")

    monkeypatch.setattr("buddy_api.analysis.provider.Session", no_aws)
    monkeypatch.setattr("buddy_api.analysis.powerpoint.Session", no_aws)

    async def run():
        async with Keys(None, None).scope(uuid4(), "claude"):
            assert personal_billing("bedrock_visual_qa")
            if source_format == "pdf":
                extraction, plan = inputs()
                opener = Opener(response_for())
                result = await BedrockProvider(
                    "eu-central-1", transport=opener.transport
                ).analyze_async(PDF, extraction, str(DECK_ID), plan)
                assert result.slides[0].number == 1
            else:
                content, extraction = source()
                opener = Opener(
                    {
                        "stop_reason": "tool_use",
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "submit_powerpoint_analysis",
                                "input": output(extraction).model_dump(mode="json"),
                            }
                        ],
                    }
                )
                result = await PowerPointProvider(
                    "eu-central-1", transport=opener.transport
                ).analyze_async(
                    content, extraction, manifest(extraction).deck_id, manifest(extraction)
                )
                assert result == output(extraction)
            assert opener.request.headers["x-api-key"] == "personal-test-key"
            assert opener.request.url.host == "api.anthropic.com"
            assert json.loads(opener.request.content)["model"] == "claude-sonnet-4-6"
        assert selected_key("claude") is None

    asyncio.run(run())


def test_personal_visual_transport_preserves_images_schema_and_verdict():
    captured = []
    verdict = {"verdict": "validated", "confidence": 0.95}

    def handle(request):
        captured.append(json.loads(request.content))
        assert request.headers["x-api-key"] == "personal"
        return httpx.Response(
            200,
            json={
                "stop_reason": "tool_use",
                "content": [
                    {"type": "tool_use", "id": "tool-1", "name": "visual_verdict", "input": verdict}
                ],
                "usage": {"input_tokens": 17, "output_tokens": 8},
            },
        )

    client = AnthropicConverse("personal", transport=httpx.MockTransport(handle))
    try:
        result = client.converse(
            modelId="eu.anthropic.claude-sonnet-4-6",
            system=[{"text": "same judge prompt"}],
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"text": "same target"},
                        {"image": {"format": "png", "source": {"bytes": b"original"}}},
                        {"image": {"format": "png", "source": {"bytes": b"executed"}}},
                    ],
                }
            ],
            inferenceConfig={"maxTokens": 700, "temperature": 0},
            toolConfig={
                "tools": [
                    {
                        "toolSpec": {
                            "name": "visual_verdict",
                            "description": "same description",
                            "inputSchema": {"json": {"type": "object"}},
                        }
                    }
                ],
                "toolChoice": {"tool": {"name": "visual_verdict"}},
            },
        )
        assert result["output"]["message"]["content"][0]["toolUse"]["input"] == verdict
        assert result["usage"] == {"inputTokens": 17, "outputTokens": 8}
        assert captured[0]["system"] == [{"type": "text", "text": "same judge prompt"}]
        assert captured[0]["tool_choice"] == {"type": "tool", "name": "visual_verdict"}
        assert [
            base64.b64decode(b["source"]["data"]) for b in captured[0]["messages"][0]["content"][1:]
        ] == [b"original", b"executed"]
    finally:
        client.close()


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_personal_provider_failure_never_retries_managed_credentials(status):
    extraction, plan = inputs()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, text="private credential contents")

    async def run():
        async with Keys(None, None).scope(uuid4(), "claude"):
            with pytest.raises(ProviderFailure) as failed:
                await BedrockProvider(
                    "eu-central-1", transport=httpx.MockTransport(handle)
                ).analyze_async(PDF, extraction, str(DECK_ID), plan)
            assert "private" not in str(failed.value)

    asyncio.run(run())
    assert len(calls) == 1 and calls[0].url.host == "api.anthropic.com"


@pytest.mark.parametrize("personal", [False, True])
def test_deepgram_preserves_eu_stream_settings_and_only_switches_key(monkeypatch, personal):
    from buddy_api.speech import DeepgramProvider, SpeechSettings, StartSpeech

    calls = []

    async def connect(url, **kwargs):
        calls.append((url, kwargs))
        return object()

    monkeypatch.setattr("buddy_api.speech.connect", connect)

    async def run():
        provider = DeepgramProvider(SpeechSettings("managed-key"))
        if personal:
            async with Keys(None, None).scope(uuid4(), "deepgram"):
                await provider.open(StartSpeech(version=1, language="en-US", sample_rate=16000))
        else:
            await provider.open(StartSpeech(version=1, language="en-US", sample_rate=16000))
        assert provider.settings.api_key == "managed-key"

    asyncio.run(run())
    assert calls[0][0].startswith("wss://api.eu.deepgram.com/v1/listen?")
    assert "sample_rate=16000" in calls[0][0]
    assert calls[0][1]["additional_headers"]["Authorization"] == "Token " + (
        "personal-test-key" if personal else "managed-key"
    )


def test_cohere_search_query_and_answer_share_personal_key_and_existing_prompts():
    from buddy_api.agent_provider import AgentSettings
    from buddy_api.information_search import InformationSearchService

    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "finish_reason": "COMPLETE",
                "message": {"content": [{"type": "text", "text": "A short answer."}]},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            service = InformationSearchService(
                AgentSettings("managed-key"),
                client,
                search_images=lambda q, limit: [],
                search=lambda q: [
                    {"title": "Source", "href": "https://example.org", "body": "Facts"}
                ],
            )
            async with Keys(None, None).scope(uuid4(), "cohere"):
                await service.query_from_speech("Explain cost", "Cost context", images=False)
                await service.answer("Explain cost")
            assert service.settings.api_key == "managed-key"

    asyncio.run(run())
    assert len(calls) == 2
    for request in calls:
        assert request.headers["Authorization"] == "Bearer personal-test-key"
        assert json.loads(request.content)["model"] == "command-a-03-2025"


@pytest.mark.parametrize("provider", ["deepgram", "cohere_chat", "bedrock_visual_qa"])
def test_personal_usage_preserves_counts_without_charging_managed_spend(
    provider, monkeypatch, capsys
):
    from buddy_api.observability import emit_usage

    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    family = "claude" if provider.startswith("bedrock") else provider.split("_")[0]

    async def run():
        async with Keys(None, None).scope(uuid4(), family):
            emit_usage(provider, input_tokens=100, output_tokens=10, audio_seconds=2)

    asyncio.run(run())
    event = json.loads(capsys.readouterr().out)
    assert event["CredentialMode"] == "personal" and event["CostMicroUsd"] == 0
    assert event["Calls"] == 1 and event["InputTokens"] == 100
    assert "personal-test-key" not in str(event)
