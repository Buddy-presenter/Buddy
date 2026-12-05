"""Session-scoped speech streaming; provider secrets and audio stay off disk/logs."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import struct
import time
from collections import deque
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from buddy_api.auth import Principal, authenticated
from buddy_api.observability import emit_live_metric, emit_usage
from buddy_api.presentation_sessions import owned_session
from buddy_api.provider_keys import PersonalKeys, selected_key
from buddy_api.session_events import SpeechEvent, publish_live_speech_event

LANGUAGES = {"en-US", "en-GB", "ar", "fr", "de", "es"}
MAX_CONSECUTIVE_INVALID_PROVIDER_RESULTS = 3
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SpeechSettings:
    api_key: str = field(repr=False)

    @classmethod
    def from_environment(cls, values: Mapping[str, str]) -> SpeechSettings | None:
        key = values.get("BUDDY_DEEPGRAM_API_KEY", "").strip()
        if not key:
            return None
        if len(key) > 512 or any(char.isspace() for char in key):
            raise ValueError("Invalid BUDDY_DEEPGRAM_API_KEY.")
        return cls(key)


class StartSpeech(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    language: str = Field(min_length=2, max_length=16)
    sample_rate: int = Field(ge=8000, le=96000)


class SpeechAuthRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["auth_refresh"]
    version: Literal[1]
    request_id: UUID
    access_token: str = Field(min_length=1, max_length=16300, repr=False)


class TranscriptEvent(BaseModel):
    """Provider-independent v1 contract; partial updates share their segment ID."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    type: Literal["transcript"] = "transcript"
    version: Literal[1] = 1
    session_id: UUID
    stream_id: UUID
    sequence: int = Field(ge=1)
    segment_id: str
    final: bool
    text: str = Field(min_length=1, max_length=4096, repr=False)
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    capture_end_ns: int = Field(gt=0)


class ProviderStream(Protocol):
    async def send(self, message: bytes | str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


class SpeechProvider(Protocol):
    async def open(self, start: StartSpeech) -> ProviderStream: ...


class SpeechFailure(Exception):
    def __init__(
        self,
        code: str,
        retryable: bool = False,
        *,
        provider_status: int | None = None,
        invalid_result_count: int | None = None,
    ):
        self.code = code
        self.retryable = retryable
        self.provider_status = provider_status
        self.invalid_result_count = invalid_result_count
        super().__init__(code)


class DeepgramProvider:
    def __init__(self, settings: SpeechSettings):
        self.settings = settings

    async def open(self, start: StartSpeech) -> ProviderStream:
        # Fixed EU destination: clients cannot select a host, model, or retention policy.
        query = urlencode(
            {
                "model": "nova-3",
                "language": start.language,
                "sample_rate": start.sample_rate,
                "encoding": "linear16",
                "channels": 1,
                "interim_results": "true",
                "endpointing": 300,
                "punctuate": "true",
                "mip_opt_out": "true",
            }
        )
        try:
            return await connect(
                "wss://api.eu.deepgram.com/v1/listen?" + query,
                additional_headers={
                    "Authorization": "Token "
                    + (selected_key("deepgram", self.settings.api_key) or "")
                },
                open_timeout=8,
                close_timeout=2,
                max_size=65536,
                max_queue=4,
                proxy=None,
                ping_interval=10,
                ping_timeout=10,
            )
        except InvalidStatus as exc:
            status = exc.response.status_code
            if status == 429:
                raise SpeechFailure("provider_rate_limited", True, provider_status=status) from None
            if status in {401, 403}:
                raise SpeechFailure("provider_configuration", provider_status=status) from None
            if status in {400, 422}:
                raise SpeechFailure("unsupported_configuration", provider_status=status) from None
            raise SpeechFailure("provider_unavailable", True, provider_status=status) from None
        except (OSError, TimeoutError):
            raise SpeechFailure("provider_unavailable", True) from None


class SpeechBudget:
    """Per-process spend bounds, additionally bounded by ECS replica count."""

    def __init__(self) -> None:
        self.owners: set[UUID] = set()

    def acquire(self, owner: UUID) -> bool:
        if owner in self.owners or len(self.owners) >= 16:
            return False
        self.owners.add(owner)
        return True


class AudioTimeline:
    def __init__(self, sample_rate: int):
        self.sample_rate = sample_rate
        self.samples = 0
        self.last_capture = 0
        self.points: deque[tuple[float, int]] = deque(maxlen=2048)
        self.started = time.monotonic()

    def accept(self, packet: bytes) -> bytes:
        if not 10 <= len(packet) <= 8200 or len(packet) % 2:
            raise SpeechFailure("invalid_audio")
        stamp = struct.unpack(">Q", packet[:8])[0]
        if not self.last_capture < stamp < 2**63:
            raise SpeechFailure("stale_audio")
        audio = packet[8:]
        samples = self.samples + len(audio) // 2
        if samples / self.sample_rate > (time.monotonic() - self.started) * 1.25 + 1:
            raise SpeechFailure("audio_rate_exceeded")
        self.samples = samples
        self.last_capture = stamp
        self.points.append((samples / self.sample_rate, stamp))
        return audio

    def capture_at(self, end: float) -> int:
        for audio_end, stamp in self.points:
            if audio_end + 1 / self.sample_rate >= end:
                return max(1, stamp - round(max(0, audio_end - end) * 1_000_000_000))
        raise SpeechFailure("invalid_provider_result")


def transcript_event(
    raw: str | bytes,
    timeline: AudioTimeline,
    session_id: UUID,
    stream_id: UUID,
    sequence: int,
) -> TranscriptEvent | None:
    try:
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        if data.get("type") == "Error":
            raise SpeechFailure("provider_unavailable", True)
        if data.get("type") != "Results":
            return None
        text = data["channel"]["alternatives"][0]["transcript"]
        if not isinstance(text, str) or len(text) > 4096:
            raise ValueError
        if not text.strip():
            return None
        start, duration = data["start"], data["duration"]
        if (
            type(start) not in {int, float}
            or type(duration) not in {int, float}
            or not math.isfinite(start)
            or not math.isfinite(duration)
            or start < 0
            or duration < 0
            or type(data["is_final"]) is not bool
        ):
            raise ValueError
        end = start + duration
        return TranscriptEvent(
            session_id=session_id,
            stream_id=stream_id,
            sequence=sequence,
            segment_id=f"{stream_id}:{round(start * 1_000_000)}",
            final=data["is_final"],
            text=text,
            start_seconds=start,
            end_seconds=end,
            capture_end_ns=timeline.capture_at(end),
        )
    except (ValueError, KeyError, IndexError, TypeError, OverflowError):
        raise SpeechFailure("invalid_provider_result") from None


async def verify_session(
    request: Request, identifier: UUID, authorization: str | None = None
) -> Principal:
    if authorization is None:
        authorization = request.headers.get("authorization")
    principal = await authenticated(request, authorization)
    database = request.app.state.database
    if database is None:
        raise HTTPException(503)
    try:
        async with database.sessions() as db:
            record = await owned_session(db, principal, identifier)
            if record.status != "active":
                raise HTTPException(409)
    except SQLAlchemyError:
        raise HTTPException(503) from None
    return principal


async def journal_transcript(
    request: Request,
    principal: Principal,
    identifier: UUID,
    event: TranscriptEvent,
    language: str,
) -> None:
    try:
        async with request.app.state.database.sessions() as db, db.begin():
            await publish_live_speech_event(
                db,
                principal,
                identifier,
                SpeechEvent(
                    stream_id=event.stream_id,
                    segment_id=event.segment_id,
                    revision=event.sequence,
                    text=event.text,
                    final=event.final,
                    language=language,
                    start_ms=round(event.start_seconds * 1000),
                    end_ms=round(event.end_seconds * 1000),
                ),
            )
    except SQLAlchemyError:
        raise SpeechFailure("event_journal_unavailable", True) from None


async def relay(
    socket: WebSocket,
    provider: ProviderStream,
    request: Request,
    identifier: UUID,
    start: StartSpeech,
    stream_id: UUID,
    principal: Principal,
    authorization: str | None = None,
) -> None:
    timeline = AudioTimeline(start.sample_rate)
    audio: asyncio.Queue[tuple[bytes, float]] = asyncio.Queue(maxsize=8)
    auth_updates: asyncio.Queue[SpeechAuthRefresh] = asyncio.Queue(maxsize=1)

    async def receive_audio() -> None:
        # Keep observing disconnects even if the provider stops reading. A
        # stalled send must not hide the native disconnect until its timeout.
        while True:
            message = await asyncio.wait_for(socket.receive(), 10)
            if message["type"] == "websocket.disconnect":
                return
            control = message.get("text")
            if control is not None:
                try:
                    if len(control) > 65536:
                        raise ValueError
                    update = SpeechAuthRefresh.model_validate_json(control)
                except ValueError:
                    raise SpeechFailure("invalid_configuration") from None
                try:
                    auth_updates.put_nowait(update)
                except asyncio.QueueFull:
                    raise SpeechFailure("auth_refresh_busy", True) from None
                continue
            packet = message.get("bytes")
            if packet is None:
                raise SpeechFailure("invalid_audio")
            pcm = timeline.accept(packet)
            try:
                # Absorb a short socket/scheduler burst, but never wait long
                # enough to hide disconnects behind an upstream write again.
                await asyncio.wait_for(audio.put((pcm, time.monotonic())), 0.25)
            except TimeoutError:
                raise SpeechFailure("audio_backlog", True) from None

    async def upload() -> None:
        while True:
            pcm, queued_at = await audio.get()
            if time.monotonic() - queued_at > 0.5:
                raise SpeechFailure("audio_backlog", True)
            await asyncio.wait_for(provider.send(pcm), 5)

    async def download() -> None:
        sequence = 0
        consecutive_invalid_results = 0
        while True:
            raw = await provider.recv()
            try:
                event = transcript_event(raw, timeline, identifier, stream_id, sequence + 1)
            except SpeechFailure as exc:
                if exc.code != "invalid_provider_result":
                    raise
                consecutive_invalid_results += 1
                if consecutive_invalid_results >= MAX_CONSECUTIVE_INVALID_PROVIDER_RESULTS:
                    raise SpeechFailure(
                        "invalid_provider_result",
                        True,
                        invalid_result_count=consecutive_invalid_results,
                    ) from None
                # A malformed or not-yet-alignable provider update must not tear down
                # an otherwise healthy stream. Discard the update, never its raw body.
                continue
            consecutive_invalid_results = 0
            if event is not None:
                sequence += 1
                await asyncio.wait_for(
                    journal_transcript(request, principal, identifier, event, start.language), 5
                )
                await asyncio.wait_for(socket.send_text(event.model_dump_json()), 5)

    async def verify() -> None:
        nonlocal authorization
        while True:
            update: SpeechAuthRefresh | None = None
            with suppress(TimeoutError):
                update = await asyncio.wait_for(auth_updates.get(), 5)
            next_authorization = (
                "Bearer " + update.access_token if update is not None else authorization
            )
            await asyncio.wait_for(verify_session(request, identifier, next_authorization), 10)
            if update is not None:
                authorization = next_authorization
                await asyncio.wait_for(
                    socket.send_json(
                        {
                            "type": "auth_refreshed",
                            "version": 1,
                            "request_id": str(update.request_id),
                        }
                    ),
                    5,
                )

    tasks = [
        asyncio.create_task(operation()) for operation in (receive_audio, upload, download, verify)
    ]
    try:
        done, _pending = await asyncio.wait(
            tasks, timeout=1800, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            raise SpeechFailure("stream_limit", True)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def speech_router(allowed_hosts: tuple[str, ...]) -> APIRouter:
    router = APIRouter()
    budget = SpeechBudget()

    async def error(
        socket: WebSocket, code: str, diagnostic_id: str, retryable: bool = False
    ) -> None:
        with suppress(RuntimeError, WebSocketDisconnect, TimeoutError, OSError):
            await asyncio.wait_for(
                socket.send_json(
                    {
                        "type": "error",
                        "code": code,
                        "retryable": retryable,
                        "diagnostic_id": diagnostic_id,
                    }
                ),
                2,
            )

    @router.websocket("/api/v1/sessions/{identifier}/speech")
    async def speech(socket: WebSocket, identifier: UUID) -> None:
        # Native clients use an Authorization header. Never accept URL tokens or cookies.
        try:
            hosts = socket.headers.getlist("host")
            host = urlsplit("//" + hosts[0]) if len(hosts) == 1 else None
            if (
                host is None
                or host.hostname not in allowed_hosts
                or host.username is not None
                or host.password is not None
                or (host.port is not None and not 1 <= host.port <= 65535)
                or host.path
                or host.query
                or host.fragment
                or socket.query_params
                or socket.headers.get("origin")
            ):
                await socket.close(code=1008)
                return
        except ValueError:
            await socket.close(code=1008)
            return
        # Reuse the HTTP authentication implementation, including live Cognito revocation.
        scope = dict(socket.scope, type="http", method="GET")
        request = Request(scope)
        owner: UUID | None = None
        credential_token = None
        provider: ProviderStream | None = None
        started = time.monotonic()
        provider_opened: float | None = None
        outcome = "closed"
        stage = "session_verification"
        provider_status: int | None = None
        invalid_result_count: int | None = None
        exception_type: str | None = None
        provider_close_code: int | None = None
        diagnostic_id = str(uuid4())
        await socket.accept()
        try:
            authorization = socket.headers.get("authorization")
            principal = await asyncio.wait_for(
                verify_session(request, identifier, authorization), 10
            )
            stage = "stream_admission"
            if not budget.acquire(principal.id):
                raise SpeechFailure("stream_busy", True)
            owner = principal.id
            adapter = cast(SpeechProvider | None, socket.app.state.speech_provider)
            stage = "provider_configuration"
            if adapter is None:
                raise SpeechFailure("speech_unconfigured")
            stage = "client_configuration"
            raw = await asyncio.wait_for(socket.receive_text(), 5)
            if len(raw) > 512:
                raise SpeechFailure("invalid_configuration")
            try:
                start = StartSpeech.model_validate_json(raw)
            except ValueError:
                raise SpeechFailure("invalid_configuration") from None
            if start.language not in LANGUAGES:
                raise SpeechFailure("unsupported_language")
            stage = "provider_connection"
            credentials = getattr(socket.app.state, "personal_keys", PersonalKeys(None, None))
            credential_token = await credentials.activate(principal.id, "deepgram")
            provider = await asyncio.wait_for(adapter.open(start), 10)
            provider_opened = time.monotonic()
            stream_id = uuid4()
            await socket.send_json({"type": "ready", "version": 1, "stream_id": str(stream_id)})
            stage = "streaming"
            await relay(
                socket,
                provider,
                request,
                identifier,
                start,
                stream_id,
                principal,
                authorization,
            )
        except HTTPException as exc:
            outcome = f"session_{exc.status_code}"
            await error(socket, outcome, diagnostic_id, exc.status_code == 503)
        except SpeechFailure as exc:
            outcome = exc.code
            provider_status = exc.provider_status
            invalid_result_count = exc.invalid_result_count
            await error(socket, outcome, diagnostic_id, exc.retryable)
        except ConnectionClosed as exc:
            outcome = "connection_lost"
            exception_type = type(exc).__name__
            if exc.rcvd is not None and 1000 <= exc.rcvd.code <= 4999:
                provider_close_code = exc.rcvd.code
            await error(socket, outcome, diagnostic_id, True)
        except (TimeoutError, OSError) as exc:
            outcome = "connection_lost"
            exception_type = type(exc).__name__
            await error(socket, outcome, diagnostic_id, True)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            outcome = "speech_unavailable"
            exception_type = type(exc).__name__
            # No exception bodies: provider/network diagnostics can contain private text/tokens.
            await error(socket, outcome, diagnostic_id)
        finally:
            try:
                if provider is not None:
                    with suppress(Exception):
                        await asyncio.shield(asyncio.wait_for(provider.close(), 3))
            finally:
                if owner is not None:
                    budget.owners.discard(owner)
            if outcome != "closed":
                logger.warning(
                    "speech_stream diagnostic_id=%s outcome=%s stage=%s duration_ms=%d "
                    "provider_status=%s invalid_result_count=%s exception_type=%s "
                    "provider_close_code=%s",
                    diagnostic_id,
                    outcome,
                    stage,
                    round((time.monotonic() - started) * 1000),
                    provider_status if provider_status is not None else "none",
                    invalid_result_count if invalid_result_count is not None else "none",
                    exception_type or "none",
                    provider_close_code if provider_close_code is not None else "none",
                )
            if provider_opened is not None:
                emit_usage("deepgram", audio_seconds=time.monotonic() - provider_opened)
            # One content-free datapoint per speech stream (#263).
            emit_live_metric(
                feature="speech",
                outcome=outcome,
                duration_ms=(time.monotonic() - started) * 1000,
            )
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=1000)
            if credential_token is not None:
                PersonalKeys.reset(credential_token)

    return router
