"""Fixed-endpoint Anthropic transport; analysis and verdict contracts stay unchanged."""

import base64
import json
from typing import Any

import httpx

ENDPOINT = "https://api.anthropic.com/v1/messages"


def anthropic_request(body: bytes, model: str, key: str) -> tuple[str, bytes, dict[str, str]]:
    payload = json.loads(body)
    payload.pop("anthropic_version", None)
    payload["model"] = model.removeprefix("eu.anthropic.")
    return (
        ENDPOINT,
        json.dumps(payload, separators=(",", ":"), allow_nan=False).encode(),
        {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            "x-api-key": key,
        },
    )


class AnthropicConverse:
    """Translate the existing bounded Converse judge request without changing its content."""

    def __init__(self, key: str, *, transport: httpx.BaseTransport | None = None):
        self.key = key
        self.client = httpx.Client(transport=transport, timeout=45, follow_redirects=False)

    def converse(self, **request: Any) -> dict[str, Any]:
        messages = []
        for message in request["messages"]:
            content = []
            for block in message["content"]:
                if "text" in block:
                    content.append({"type": "text", "text": block["text"]})
                else:
                    image = block["image"]
                    content.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/" + image["format"],
                                "data": base64.b64encode(image["source"]["bytes"]).decode("ascii"),
                            },
                        }
                    )
            messages.append({"role": message["role"], "content": content})
        tools = request["toolConfig"]
        body = {
            "system": [{"type": "text", "text": b["text"]} for b in request["system"]],
            "messages": messages,
            "max_tokens": request["inferenceConfig"]["maxTokens"],
            "temperature": request["inferenceConfig"]["temperature"],
            "tools": [
                {
                    "name": t["toolSpec"]["name"],
                    "description": t["toolSpec"]["description"],
                    "input_schema": t["toolSpec"]["inputSchema"]["json"],
                }
                for t in tools["tools"]
            ],
            "tool_choice": {"type": "tool", "name": tools["toolChoice"]["tool"]["name"]},
        }
        endpoint, raw, headers = anthropic_request(
            json.dumps(body).encode(), request["modelId"], self.key
        )
        with self.client.stream("POST", endpoint, content=raw, headers=headers) as response:
            if response.status_code != 200:
                raise ValueError("Visual provider unavailable")
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > 65536:
                    raise ValueError("Visual provider response limit")
        result = json.loads(data)
        blocks = []
        for b in result["content"]:
            if b["type"] == "tool_use":
                blocks.append(
                    {"toolUse": {"name": b["name"], "input": b["input"], "toolUseId": b["id"]}}
                )
            elif b["type"] == "text":
                blocks.append({"text": b["text"]})
            else:
                raise ValueError("Unexpected visual provider block")
        usage = result.get("usage", {})
        return {
            "output": {"message": {"content": blocks}},
            "stopReason": result["stop_reason"],
            "usage": {
                "inputTokens": usage.get("input_tokens", 0),
                "outputTokens": usage.get("output_tokens", 0),
            },
        }

    def close(self) -> None:
        self.client.close()
