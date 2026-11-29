"""Optional Langfuse tracing of live decisions (#263).

Off unless ``BUDDY_LANGFUSE_PUBLIC_KEY`` and ``BUDDY_LANGFUSE_SECRET_KEY`` are set
(``BUDDY_LANGFUSE_HOST`` defaults to Langfuse's EU cloud). Each decision becomes one trace
with content-free metadata only: what Buddy decided, why, how confident, how long each
phase took and which model decided. No speech, slide text, options or images are sent.

Traces are posted in the background after the response is ready, bounded in number, with a
short timeout; tracing can never delay or fail a decision.
"""

import asyncio
import json
import os
import secrets
import time
from typing import Any
from uuid import UUID

import httpx

MAX_PENDING = 64


def _attribute(key: str, value: object) -> dict[str, object]:
    """An OTLP/JSON key-value attribute (string or string array)."""
    if isinstance(value, list):
        return {
            "key": key,
            "value": {"arrayValue": {"values": [{"stringValue": str(v)} for v in value]}},
        }
    return {"key": key, "value": {"stringValue": str(value)}}


class DecisionTracer:
    def __init__(
        self,
        public_key: str,
        secret_key: str,
        host: str = "https://cloud.langfuse.com",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # Langfuse's v3 ingestion API stopped accepting traces on 16 Nov 2026; traces now go
        # to its OpenTelemetry endpoint.
        self.url = host.rstrip("/") + "/api/public/otel/v1/traces"
        self.auth = (public_key, secret_key)
        self.client = client or httpx.AsyncClient(timeout=3, follow_redirects=False)
        self.pending: set[asyncio.Task[None]] = set()

    @classmethod
    def from_environment(cls) -> "DecisionTracer | None":
        public = os.environ.get("BUDDY_LANGFUSE_PUBLIC_KEY", "").strip()
        secret = os.environ.get("BUDDY_LANGFUSE_SECRET_KEY", "").strip()
        if not public or not secret:
            return None
        host = os.environ.get("BUDDY_LANGFUSE_HOST", "").strip() or "https://cloud.langfuse.com"
        if not host.startswith("https://"):
            return None
        return cls(public, secret, host)

    def record(self, decision: dict[str, Any]) -> None:
        """Queue one decision trace; drop it if too many are already in flight."""
        if len(self.pending) >= MAX_PENDING:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._send(decision))
        except RuntimeError:
            return
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _send(self, decision: dict[str, Any]) -> None:
        """One OpenTelemetry span per decision (Langfuse's OTLP/HTTP JSON endpoint)."""
        end = time.time_ns()
        elapsed = decision.get("elapsed_ms")
        start = end - int(float(elapsed) * 1_000_000) if isinstance(elapsed, (int, float)) else end
        metadata = {
            key: decision.get(key)
            for key in (
                "reason",
                "decision_source",
                "model",
                "confidence",
                "elapsed_ms",
                "phase_timings_ms",
                "search",
                "panel",
                "failure_detail",
            )
        }
        outcome = str(decision.get("outcome", "other"))
        attributes = [
            _attribute("langfuse.trace.name", "live-decision"),
            _attribute("langfuse.observation.type", "span"),
            _attribute("langfuse.trace.tags", [outcome, str(decision.get("model", ""))]),
            _attribute(
                "langfuse.observation.output",
                json.dumps({"outcome": decision.get("outcome"), "tool": decision.get("tool")}),
            ),
            *(
                _attribute(f"langfuse.{level}.metadata.{key}", json.dumps(value, default=str))
                for key, value in metadata.items()
                if value is not None
                for level in ("trace", "observation")
            ),
        ]
        if decision.get("session_id"):
            attributes.append(_attribute("langfuse.session.id", str(decision["session_id"])))
        environment = os.environ.get("BUDDY_ENVIRONMENT", "development")
        body = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            _attribute("service.name", "buddy-api"),
                            _attribute("deployment.environment", environment),
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "buddy.decisions"},
                            "spans": [
                                {
                                    "traceId": UUID(str(decision["decision_id"])).hex,
                                    "spanId": secrets.token_hex(8),
                                    "name": "live-decision",
                                    "kind": 1,
                                    "startTimeUnixNano": str(start),
                                    "endTimeUnixNano": str(end),
                                    "attributes": attributes,
                                    "status": {"code": 1},
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        try:
            await self.client.post(self.url, json=body, auth=self.auth)
        except (httpx.HTTPError, OSError, ValueError):
            return  # Tracing never affects presenting.

    async def aclose(self) -> None:
        if self.pending:
            await asyncio.wait(self.pending, timeout=2)
        await self.client.aclose()
