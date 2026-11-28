"""Optional Langfuse tracing of live decisions (#263).

Off unless ``BUDDY_LANGFUSE_PUBLIC_KEY`` and ``BUDDY_LANGFUSE_SECRET_KEY`` are set
(``BUDDY_LANGFUSE_HOST`` defaults to Langfuse's EU cloud). Each decision becomes one trace
with content-free metadata only: what Buddy decided, why, how confident, how long each
phase took and which model decided. No speech, slide text, options or images are sent.

Traces are posted in the background after the response is ready, bounded in number, with a
short timeout; tracing can never delay or fail a decision.
"""

import asyncio
import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

MAX_PENDING = 64


class DecisionTracer:
    def __init__(
        self,
        public_key: str,
        secret_key: str,
        host: str = "https://cloud.langfuse.com",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.url = host.rstrip("/") + "/api/public/ingestion"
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
        now = datetime.now(UTC).isoformat()
        trace = {
            "id": str(decision["decision_id"]),
            "timestamp": now,
            "name": "live-decision",
            "environment": os.environ.get("BUDDY_ENVIRONMENT", "development"),
            "sessionId": str(decision.get("session_id", "")) or None,
            "tags": [str(decision.get("outcome", "other")), str(decision.get("model", ""))],
            "output": {"outcome": decision.get("outcome"), "tool": decision.get("tool")},
            "metadata": {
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
            },
        }
        body = {
            "batch": [{"id": str(uuid4()), "timestamp": now, "type": "trace-create", "body": trace}]
        }
        try:
            await self.client.post(self.url, json=body, auth=self.auth)
        except (httpx.HTTPError, OSError):
            return  # Tracing never affects presenting.

    async def aclose(self) -> None:
        if self.pending:
            await asyncio.wait(self.pending, timeout=2)
        await self.client.aclose()
