"""Opt-in live measurement of the time and money behind one successful slide action.

Replays scripted speech through the real local stack: a loopback API on an isolated
PostgreSQL schema, the real desktop Present page (speech context, agent loop, transition
policy, PDF player or Windows PowerPoint) and the real Jev API. Identity is replaced only
at the loopback test boundary; no other cloud service is used. The Jev key is read from
the environment and never written. Nothing runs without --live.

Each run writes, per source format: ``run.json`` (conditions), ``lines.jsonl`` (one record
per scripted line), ``calls.jsonl`` (one record per decision request with the token usage
Jev reported) and ``desktop.log`` (the desktop's content-free latency/policy events).
``scripts/operating_cost_report.py`` turns those records into the published summary.
"""

import argparse
import asyncio
import contextvars
import json
import logging
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn
from backend.tests.support.database import migrate
from sqlalchemy.schema import CreateSchema, DropSchema
from tests.integration.jev_comparison_fixtures import SLIDES, document, sources

from buddy_api.agent_provider import JEV_MODEL
from buddy_api.app import create_app
from buddy_api.auth import Principal, authenticated
from buddy_api.config import Settings
from buddy_api.extraction.runner import extract_pdf, extract_pptx
from buddy_api.persistence.database import Database
from buddy_api.persistence.engine import create_engine
from buddy_api.persistence.settings import DatabaseSettings

# Speech is replayed at the recogniser boundary, one interim hypothesis per word.
WORD_SECONDS = 0.4  # 150 words a minute, the pace used by the continuous-listening study.
ENDPOINT_SECONDS = 0.3  # The final arrives after the 300 ms endpointing silence Buddy asks for.
PAUSE_SECONDS = 1.0  # Silence between scripted lines, after the previous line has settled.
SETTLE_MIN_SECONDS = 1.5  # Shortest wait after a final before the next line starts.
SETTLE_MAX_SECONDS = 8.0  # Longest wait for decisions and players to become idle.

# Neutral narration: nothing here asks for an action.
NARRATION = (
    "I think the whole team can be proud of how this came together.",
    "This is something we have spent a lot of time on over the last few months.",
    "Keep this in mind as we go through the rest of the presentation.",
    "Honestly this was a bit of a surprise for all of us.",
)
# Per slide: the sentence that moves to it, the item Jev should zoom into, and the explicit
# highlight command the desktop resolves on its own. Card indexes refer to SLIDES.
WALK = (
    (None, "the operating margin", 1, "Highlight the cash reserves.", 2),
    (
        "Okay, now let's talk about the product roadmap.",
        "the Borealis launch",
        1,
        "Highlight the migration.",
        3,
    ),
    (
        "So next I want to cover how our customers performed.",
        "customer retention",
        0,
        "Highlight customer satisfaction.",
        3,
    ),
    (
        "Let's turn to security and privacy.",
        "multi factor authentication",
        1,
        "Highlight encryption.",
        0,
    ),
    (
        "Now a word about hiring and staffing.",
        "engineering hiring",
        0,
        "Highlight the training budget.",
        3,
    ),
    ("Let's look at revenue by region.", "the south region", 1, "Highlight north revenue.", 0),
    ("Okay, on to how the system performed.", "availability", 2, "Highlight throughput.", 3),
    (
        "Finally, our next steps and the risks.",
        "supplier risk",
        1,
        "Highlight the rollout checklist.",
        2,
    ),
)
SPOKEN_RESET = "Okay, let's go back to the whole slide."  # Contextual: Jev decides.


@dataclass(frozen=True)
class Line:
    id: str
    slide: int  # Zero-based slide on screen when the line starts.
    text: str
    expect: str  # navigate, zoom_region, highlight_region, reset_view or no_action
    target: int | str | None = None  # Destination slide index or saved action ID.
    needs_focus: bool = False


def script() -> list[Line]:
    """The fixed walk through the deck; expected actions are written before any run."""
    lines: list[Line] = []
    for index, (move, item, zoom_card, highlight, highlight_card) in enumerate(WALK):
        prefix = f"s{index}"
        if move is not None:
            lines.append(Line(f"{prefix}-move", index - 1, move, "navigate", index))
        lines.append(Line(f"{prefix}-talk", index, NARRATION[index % len(NARRATION)], "no_action"))
        zoom_reset, highlight_reset = (
            ("Zoom out.", SPOKEN_RESET)
            if index % 2 == 0
            else (SPOKEN_RESET, "Remove the highlight.")
        )
        lines += [
            Line(
                f"{prefix}-zoom",
                index,
                f"Okay, so let's zoom in on {item}.",
                "zoom_region",
                f"s{index}-card{zoom_card}-zoom_region",
            ),
            Line(f"{prefix}-zoom-reset", index, zoom_reset, "reset_view", needs_focus=True),
            Line(
                f"{prefix}-highlight",
                index,
                highlight,
                "highlight_region",
                f"s{index}-card{highlight_card}-highlight_region",
            ),
            Line(
                f"{prefix}-highlight-reset", index, highlight_reset, "reset_view", needs_focus=True
            ),
        ]
    return lines


# The decision request being served, so its Jev usage and decision event can be joined.
CURRENT_CALL: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "measured_call", default=None
)
_IDENTIFIER = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ACTION = re.compile(r"/actions/[^/]+/")


class MeasuredCalls:
    """ASGI wrapper: one record per decision request; counts every other API route."""

    def __init__(self, app: Any, origin_ns: int):
        self.app, self.origin_ns = app, origin_ns
        self.records: list[dict[str, Any]] = []
        self.routes: Counter[str] = Counter()
        self.line: str | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        route = _ACTION.sub("/actions/{action}/", _IDENTIFIER.sub("{id}", path))
        self.routes[scope["method"] + " " + route] += 1
        if not (scope["method"] == "POST" and path.endswith("/agent")):
            await self.app(scope, receive, send)
            return
        record: dict[str, Any] = {
            "call": len(self.records) + 1,
            "line": self.line,
            "started_ms": (time.monotonic_ns() - self.origin_ns) // 1_000_000,
            "status": None,
            "decision": None,
            "jev": [],
        }
        self.records.append(record)
        token = CURRENT_CALL.set(record)

        async def observe(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                record["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, observe)
        finally:
            record["finished_ms"] = (time.monotonic_ns() - self.origin_ns) // 1_000_000
            CURRENT_CALL.reset(token)


class DecisionEvents:
    """Tee stdout and attach the API's content-free decision event to its request."""

    def __init__(self, stream: Any):
        self.stream = stream

    def write(self, text: str) -> int:
        if text.startswith('{"event":"presentation_agent_decision"'):
            record = CURRENT_CALL.get()
            if record is not None:
                event = json.loads(text)
                record["decision"] = {
                    key: event.get(key)
                    for key in (
                        "decision_id",
                        "tool",
                        "search",
                        "panel",
                        "reason",
                        "elapsed_ms",
                        "model",
                        "decision_source",
                        "phase",
                        "phase_timings_ms",
                        "failure_detail",
                    )
                }
        return int(self.stream.write(text))

    def flush(self) -> None:
        self.stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)


class MeasuredJev(httpx.AsyncBaseTransport):
    """Pass Jev requests through unchanged and keep the token usage Jev reports."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        call: dict[str, Any] = {
            "status": None,
            "provider_ms": None,
            "input_tokens": None,
            "output_tokens": None,
            "image": "typesafe-danger-zone-images" in request.headers,
            "request_bytes": len(request.content),
        }
        record = CURRENT_CALL.get()
        if record is not None:
            record["jev"].append(call)
        started = time.perf_counter()
        response = await self.inner.handle_async_request(request)
        try:
            body = b"".join([chunk async for chunk in response.stream])  # type: ignore[attr-defined]
        finally:
            await response.aclose()
        call["provider_ms"] = round((time.perf_counter() - started) * 1000)
        call["status"] = response.status_code
        try:
            usage = httpx.Response(200, headers=response.headers, content=body).json()["usage"]
            call["input_tokens"] = int(usage["input_tokens"])
            call["output_tokens"] = int(usage["output_tokens"])
        except (ValueError, KeyError, TypeError):
            pass
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=httpx.ByteStream(body),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self.inner.aclose()


class DesktopEvents(logging.Handler):
    """Keep the desktop's content-free latency, policy and speech-scheduling events."""

    KINDS = ("presentation_latency ", "presentation_policy ", "presentation_speech ")

    def __init__(self, origin_ns: int):
        super().__init__(logging.INFO)
        self.origin_ns = origin_ns
        self.lines: list[tuple[int, str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if record.name.startswith("buddy_desktop") and any(k in message for k in self.KINDS):
            self.lines.append((time.monotonic_ns(), record.levelname, message))

    def text(self) -> str:
        return "".join(
            f"t_ms={(stamp - self.origin_ns) // 1_000_000} {level} {message}\n"
            for stamp, level, message in self.lines
        )


_FIELDS = re.compile(r"([a-z_]+)=([^\s]+)")


def fields(message: str) -> dict[str, str]:
    return dict(_FIELDS.findall(message))


def matches(line: Line, event: dict[str, str]) -> bool:
    """Whether a finished action is the one the line asked for."""
    tool = event.get("tool")
    if line.expect == "navigate":
        return tool in {"next_slide", "previous_slide", "go_to_slide"}
    if line.expect == "reset_view":
        return tool == "reset_view"
    return tool == line.expect and event.get("action") == line.target


def action_timing(
    stamp: int,
    event: dict[str, str],
    *,
    local_ids: set[str | None],
    first_word_ns: int,
    last_word_ns: int,
) -> dict[str, Any]:
    """One finished action of a line, timed from capture and from the spoken words."""
    return {
        "decision_id": event.get("decision_id"),
        "route": "local" if event.get("decision_id") in local_ids else "server",
        "tool": event.get("tool"),
        "action": event.get("action"),
        "outcome": event.get("outcome"),
        "capture_to_action_ms": int(event.get("capture_to_action_ms", -1)),
        "last_word_to_action_ms": (stamp - last_word_ns) // 1_000_000,
        "first_word_to_action_ms": (stamp - first_word_ns) // 1_000_000,
    }


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def saved_action_ids() -> frozenset[str]:
    """Zoom and highlight of the two items each slide's lines name: 32 saved actions.

    A PDF analysis holds at most 40 grounded actions. Both kinds stay for each item, so
    Jev still chooses between zoom and highlight, and between items, on every slide.
    """
    return frozenset(
        f"s{index}-card{card}-{kind}"
        for index, (_, _, zoom_card, _, highlight_card) in enumerate(WALK)
        for card in (zoom_card, highlight_card)
        for kind in ("zoom_region", "highlight_region")
    )


async def seed(settings: DatabaseSettings, kind: str, path: Path) -> dict[str, Any]:
    """A synthetic owner, deck, extraction and saved analysis with actions on every slide."""
    database = Database(settings)
    try:
        extracted = (extract_pdf if kind == "pdf" else extract_pptx)(
            path, source_revision="operating-cost-v1"
        )
        async with database.transaction() as repos:
            owner = (await repos.users.create("synthetic-operating-cost-" + uuid4().hex)).id
            deck = await repos.decks.create(
                owner_id=owner, title="Synthetic operating cost " + kind, source_format=kind
            )
            job = await repos.jobs.create(owner_id=owner, deck_id=deck.id)
            extraction = await repos.extractions.save(
                owner_id=owner, deck_id=deck.id, extraction=extracted
            )
            doc = document(extracted, deck.id, job.id, extraction.id, saved_action_ids())
            # The desktop opens the local file below, so the source is never uploaded.
            deck.source_key = f"sources/{owner}/{deck.id}/original.{kind}"
            deck.source_version_id = "local-measurement"
            deck.source_revision, deck.source_sha256 = (
                extracted.source_revision,
                extracted.source_sha256,
            )
            deck.source_size_bytes = path.stat().st_size
            deck.source_slide_count = len(extracted.slides)
            saved = await repos.analyses.create(
                owner_id=owner, deck_id=deck.id, version=1, document=doc
            )
            # As processing leaves it: a PDF awaits visual checks, a PowerPoint is complete.
            job.status = (
                "analysis_ready" if saved.publication == "published" else "analysis_partial"
            )
            job.stage_state, job.progress = "succeeded", 100
            job.source_revision = extracted.source_revision
            job.extraction_id = extraction.id
            return {
                "owner": owner,
                "deck": deck.id,
                "analysis": saved.id,
                "revision": extracted.source_revision,
                "slide_ids": [slide.id for slide in extracted.slides],
            }
    finally:
        await database.close()


def main() -> int:  # noqa: C901 - one linear, documented measurement procedure
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--format", required=True, choices=("pdf", "pptx"))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--partial-growth-chars",
        type=int,
        default=None,
        help="Check unfinished speech after this many new characters (shipped: 10)",
    )
    parser.add_argument("--limit", type=int, default=0, help="Run only the first N lines")
    args = parser.parse_args()
    key = os.environ.get("TYPESAFE_API_KEY") or os.environ.get("BUDDY_JEV_API_KEY")
    if not key:
        parser.error("Set TYPESAFE_API_KEY (or BUDDY_JEV_API_KEY) in the environment")
    url = os.environ.get("BUDDY_TEST_DATABASE_URL")
    if not url or not DatabaseSettings(url).connection_url().database.endswith("_test"):
        parser.error("Set BUDDY_TEST_DATABASE_URL to a disposable *_test PostgreSQL database")
    if sys.platform != "win32" and args.format == "pptx":
        parser.error("PowerPoint measurement needs Windows with desktop PowerPoint")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("The output folder must be new or empty")
    args.output.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    import buddy_desktop.agent_loop as agent_loop
    from buddy_desktop.config import AppConfig
    from buddy_desktop.navigation import (
        navigation_intent,
        region_intent,
        reset_intent,
        spoken_figures,
    )
    from buddy_desktop.powerpoint import PowerPointAutomation
    from buddy_desktop.powerpoint_contract import PowerPointAction, PowerPointError
    from buddy_desktop.powerpoint_review import PowerPointReviewSession
    from buddy_desktop.review_service import ReviewService
    from buddy_desktop.visuals import apply_theme
    from buddy_desktop.window import MainWindow

    if args.partial_growth_chars is not None:
        agent_loop.PARTIAL_GROWTH_CHARS = args.partial_growth_chars
    if args.format == "pptx" and PowerPointAutomation._powerpoint_process_running():
        parser.error("Close PowerPoint first; the run opens and closes its own synthetic deck")

    origin_ns = time.monotonic_ns()
    admin = DatabaseSettings(url)
    schema = "buddy_cost_" + uuid4().hex
    database_settings = replace(admin, schema=schema)
    work = Path(tempfile.mkdtemp(prefix="buddy-operating-cost-"))
    paths = sources(work / "sources")
    source = paths[args.format]

    async def create_schema(create: bool) -> None:
        engine = create_engine(admin)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    CreateSchema(schema) if create else DropSchema(schema, cascade=True)
                )
        finally:
            await engine.dispose()

    asyncio.run(create_schema(True))
    events = DesktopEvents(origin_ns)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(events)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    real_stdout = sys.stdout
    sys.stdout = DecisionEvents(real_stdout)  # type: ignore[assignment]
    server = None
    server_thread = None
    window = None
    review_session = None
    lines_out: list[dict[str, Any]] = []
    measured: MeasuredCalls | None = None
    office_version = None
    api_conditions: dict[str, Any] = {}
    identity_patches: list[Any] = []
    try:
        asyncio.run(migrate(database_settings))
        fixture = asyncio.run(seed(database_settings, args.format, source))
        settings = replace(
            Settings.from_environment(
                {
                    "BUDDY_ENVIRONMENT": "test",
                    "BUDDY_AGENT_ENABLED": "true",
                    "BUDDY_JEV_API_KEY": key,
                }
            ),
            database=database_settings,
        )
        api = create_app(settings)
        owner = fixture["owner"]

        async def identity() -> Principal:
            return Principal(owner, "synthetic@example.test")

        async def direct_identity(_request: Any, _authorization: Any) -> Principal:
            return await identity()

        # Routes that verify identity outside FastAPI's dependency injection.
        for module in ("authorization", "session_events", "speech"):
            identity_patches.append(patch(f"buddy_api.{module}.authenticated", direct_identity))
            identity_patches[-1].start()
        api.dependency_overrides[authenticated] = identity
        runtime = api.state.presentation_agent
        provider = runtime.provider
        provider.client = httpx.AsyncClient(
            follow_redirects=False, timeout=provider.deadline, transport=MeasuredJev()
        )
        api_conditions = {
            "jev_deadline_seconds": provider.deadline,
            "jev_threshold": provider.threshold,
            "jev_presenting_floor": provider.presenting_floor,
            "requests_per_minute": runtime.settings.requests_per_minute,
            "candidate_mode": runtime.settings.candidate_mode,
        }
        measured = MeasuredCalls(api, origin_ns)
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(measured, host="127.0.0.1", port=port, log_level="warning")
        )
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        deadline = time.monotonic() + 30
        while not server.started:
            if time.monotonic() > deadline or not server_thread.is_alive():
                raise RuntimeError("The local API did not start")
            time.sleep(0.05)
        config = AppConfig(f"http://127.0.0.1:{port}", 5.0)
        access = "local-measurement"

        # Owner approval makes every saved action live-eligible (no cloud visual check).
        review = ReviewService(config, access)
        analysis = review.analysis(fixture["deck"], args.format)
        for slide in analysis.slides:
            for action in slide.actions:
                analysis = review.set_manual_approval(analysis, action, approve=True)
        if not all(a.usable for s in analysis.slides for a in s.actions):
            raise RuntimeError("Saved actions did not become eligible")

        app = QApplication.instance() or QApplication([])
        apply_theme(app)
        window = MainWindow(
            config,
            QSettings(str(work / "settings.ini"), QSettings.Format.IniFormat),
        )
        window.setWindowTitle("Buddy - operating cost measurement")
        window.resize(1280, 900)
        window.show()
        window.navigation.setCurrentRow(3)
        page = window.present

        def pump(seconds: float = 0.0) -> None:
            until = time.monotonic() + seconds
            while True:
                app.processEvents()
                if time.monotonic() >= until:
                    return
                time.sleep(0.002)

        def wait(predicate: Callable[[], bool], timeout: float, what: str) -> None:
            limit = time.monotonic() + timeout
            while not predicate():
                pump(0.01)
                if time.monotonic() > limit:
                    raise RuntimeError("Timed out waiting for " + what)

        pump(0.5)
        slide_ids: list[str] = fixture["slide_ids"]
        if args.format == "pdf":
            page.load_pdf(
                source.read_bytes(), deck_id=str(fixture["deck"]), revision=fixture["revision"]
            )
            wait(lambda: page.executor.manifest is not None, 30, "the PDF to open")
            page.set_account_identity(str(owner), access)
        else:
            page.set_account_identity(str(owner), access)
            review_session = PowerPointReviewSession()
            with ThreadPoolExecutor(1) as pool:
                opened = pool.submit(review_session.open, source.read_bytes(), analysis, 0)
                wait(opened.done, 90, "PowerPoint to open the synthetic deck")
                opened.result()

                def version() -> str:
                    pythoncom, client = review_session.automation._start_com()
                    try:
                        office = client.Dispatch("PowerPoint.Application")
                        return f"{office.Version}.{office.Build}"
                    finally:
                        review_session.automation._end_com(pythoncom)

                office_version = pool.submit(version).result(timeout=30)
            assert review_session.binding is not None
            page.bind_saved_powerpoint(review_session.binding)
            slide_ids = [s.slide_id for s in review_session.binding.slides]
        wait(
            lambda: page._session is not None and page._context_connected,
            60,
            "the presentation session and its event stream",
        )
        page.microphone._enabled = True  # Speech is replayed; no microphone is opened.
        # Opt in only after the page has adopted this session: adopting a new session turns
        # suggestions off again, so an earlier opt-in would be silently undone.
        wait(
            lambda: page._agent_session_id == page._session.id and page.agent_enabled.isEnabled(),
            30,
            "the page to adopt the session",
        )
        page.agent_enabled.setChecked(True)
        wait(page.policy_enabled.isEnabled, 20, "automatic actions to become available")
        page.policy_enabled.setChecked(True)
        pump(1.0)
        if not (page.agent.enabled and page.policy.enabled):
            raise RuntimeError("Suggestions or automatic actions did not stay on")
        wait(lambda: page._generated_analysis is not None, 30, "the saved analysis")
        wait(lambda: not page._pdf_warming, 60, "PDF warm-up")
        # Present as a presenter does: Buddy Mini, with the PDF fullscreen or the PowerPoint
        # slideshow in front (native zoom refuses a slideshow covered by another window).
        wait(lambda: page.mini_session_id() is not None, 30, "a presentable session")
        window._toggle_mini()
        pump(2.0)

        def visible() -> dict[str, Any]:
            state = page._current_local_state()
            if state is None:
                return {"slide": None, "focus": None, "action": None}
            return {
                "slide": slide_ids.index(state.active_slide_id)
                if state.active_slide_id in slide_ids
                else None,
                "focus": state.focus_view,
                "action": page._accepted_action_id,
            }

        def idle() -> bool:
            return not (
                page.agent.runner.busy
                or page.policy_runner.busy
                or page._policy_check is not None
                or page._policy_execution is not None
                or page._native_completion is not None
                or page.executor.busy
                or page.powerpoint_runner.busy
                or page._queued_powerpoint_action is not None
                or page.session_runner.busy
                or page._session_pending_state is not None
            )

        def settle(minimum: float) -> None:
            started = time.monotonic()
            while True:
                pump(0.01)
                elapsed = time.monotonic() - started
                if (elapsed >= minimum and idle()) or elapsed >= SETTLE_MAX_SECONDS:
                    break
            wait(lambda: time.monotonic_ns() >= page.policy._hold_until, 10, "the policy hold")

        def manual(kind: str, slide: int | None = None) -> None:
            """The presenter's own correction, through the same controls as the toolbar."""
            if args.format == "pdf":
                if kind == "reset_view":
                    page.send("reset_view")
                else:
                    page.send("go_to_slide", {"target_slide_id": slide_ids[slide or 0]})
            else:
                info = page._powerpoint_info
                assert info is not None
                action = (
                    PowerPointAction("reset_view", info)
                    if kind == "reset_view"
                    else PowerPointAction("go_to_slide", info, slide_number=(slide or 0) + 1)
                )
                try:
                    page._queue_powerpoint_action(action)
                except PowerPointError:
                    return
            settle(0.3)

        stream = str(uuid4())
        sequence = 0
        session_epoch_ns = time.monotonic_ns()

        def hypothesis(segment: str, words: list[str], final: bool, start: float, end_ns: int):
            nonlocal sequence
            sequence += 1
            session = page._session
            if session is None:
                return
            page._speech_transcript(
                {
                    "session_id": session.id,
                    "stream_id": stream,
                    "sequence": sequence,
                    "segment_id": segment,
                    "final": final,
                    "text": " ".join(words),
                    "start_seconds": start,
                    "end_seconds": (end_ns - session_epoch_ns) / 1e9,
                    "capture_end_ns": end_ns,
                    "latency_ms": 0,
                }
            )

        def say(text: str) -> tuple[int, int]:
            """Speak one sentence word by word; returns its first-word and last-word ends."""
            words = text.split()
            start_ns = time.monotonic_ns()
            start = (start_ns - session_epoch_ns) / 1e9
            segment = f"{stream}:{round(start * 1_000_000)}"
            end_ns = first_ns = start_ns
            for count in range(1, len(words) + 1):
                pump(max(0.0, (start_ns + count * WORD_SECONDS * 1e9 - time.monotonic_ns()) / 1e9))
                end_ns = time.monotonic_ns()
                first_ns = end_ns if count == 1 else first_ns
                hypothesis(segment, words[:count], False, start, end_ns)
            pump(ENDPOINT_SECONDS)
            hypothesis(segment, words, True, start, end_ns)
            return first_ns, end_ns

        def slideshow_in_front() -> bool:
            """Keep the PowerPoint slideshow in front, as it is for a presenter.

            Native zoom only runs on the foreground, uncovered slideshow. A scripted run has
            no presenter at the keyboard, so another window can hold the foreground; this
            returns whether the slideshow had to be brought back.
            """
            info = page._powerpoint_info
            if args.format != "pptx" or info is None:
                return False
            import ctypes

            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            current = user32.GetForegroundWindow()
            if current == info.window_id:
                return False
            other = user32.GetWindowThreadProcessId(current, None)
            this = kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(this, other, True)
            try:
                user32.BringWindowToTop(info.window_id)
                user32.SetForegroundWindow(info.window_id)
            finally:
                user32.AttachThreadInput(this, other, False)
            return True

        def local_route(text: str) -> bool:
            return bool(
                navigation_intent(text)
                or region_intent(text)
                or reset_intent(text)
                or spoken_figures(text)
            )

        lines = script()
        if args.limit:
            lines = lines[: args.limit]
        for line in lines:
            ready = {
                "agent": page.agent.enabled,
                "automatic_actions": page.policy.enabled,
                "session": page._session is not None,
                "event_stream": page._context_connected,
                "state_sync_pending": page._session_pending_state is not None,
                "restore_pending": page._session_restore_state is not None,
                "slideshow_verified": page._powerpoint_verified if args.format == "pptx" else None,
            }
            if not (ready["agent"] and ready["automatic_actions"] and ready["session"]):
                # Never record misses for a presentation that stopped listening.
                raise RuntimeError("The presentation stopped being live: " + json.dumps(ready))
            before = visible()
            corrected = False
            if line.needs_focus and before["focus"] == "slide":
                # The action this line would undo never ran; there is nothing to reset.
                lines_out.append(
                    {
                        "line": line.id,
                        "expect": line.expect,
                        "target": line.target,
                        "result": "skipped_no_focus",
                        "before": before,
                    }
                )
                continue
            if before["slide"] != line.slide or (
                not line.needs_focus and before["focus"] != "slide"
            ):
                corrected = True
                if before["focus"] != "slide":
                    manual("reset_view")
                if visible()["slide"] != line.slide:
                    manual("go_to_slide", line.slide)
                before = visible()
            refocused = slideshow_in_front()
            pump(PAUSE_SECONDS)
            measured.line = line.id
            first_event = len(events.lines)
            line_start = time.monotonic_ns()
            first_word_ns, last_word_ns = say(line.text)
            final_ns = time.monotonic_ns()
            settle(SETTLE_MIN_SECONDS)
            after = visible()
            window_events = events.lines[first_event:]
            finished = [
                (stamp, fields(message))
                for stamp, _, message in window_events
                if "event=action_finished" in message
            ]
            local_ids = {
                fields(message).get("decision_id")
                for _, _, message in window_events
                if "event=local_navigation" in message
            }
            completed = [(stamp, f) for stamp, f in finished if f.get("outcome") == "completed"]
            correct_events = [(stamp, f) for stamp, f in completed if matches(line, f)]
            if line.expect == "no_action":
                result = "false_action" if completed else "correct_abstention"
            elif line.expect == "navigate" and correct_events and after["slide"] != line.target:
                result = "wrong"
            elif correct_events:
                result = "correct"
            elif completed:
                result = "wrong"
            else:
                result = "missed"

            timing = partial(
                action_timing,
                local_ids=local_ids,
                first_word_ns=first_word_ns,
                last_word_ns=last_word_ns,
            )
            lines_out.append(
                {
                    "line": line.id,
                    "expect": line.expect,
                    "target": line.target,
                    "words": len(line.text.split()),
                    "predicted_route": "local" if local_route(line.text) else "jev",
                    "corrected_before": corrected,
                    "refocused_slideshow": refocused,
                    "ready": ready,
                    "before": before,
                    "after": after,
                    "result": result,
                    "actions": [timing(stamp, f) for stamp, f in finished],
                    # The action this line asked for, when it became visible.
                    "success": timing(*correct_events[0]) if result == "correct" else None,
                    "speech_ms": (final_ns - line_start) // 1_000_000,
                }
            )
            print(json.dumps({"line": line.id, "result": result}), file=real_stdout, flush=True)
        measured.line = None
        page.policy_enabled.setChecked(False)
        page.agent_enabled.setChecked(False)
        settle(0.5)
    finally:
        sys.stdout = real_stdout
        root.removeHandler(events)
        if window is not None:
            page = window.present
            page.shutdown()
            page.powerpoint_runner.wait_for_shutdown()
            page.session_runner.wait_for_shutdown()
            page.policy_runner.wait_for_shutdown()
            window.close()
        if review_session is not None:

            def close_office() -> None:
                review_session.close()
                # The run started PowerPoint (none was running), so quit it once it is empty.
                pythoncom, client = review_session.automation._start_com()
                try:
                    office = client.Dispatch("PowerPoint.Application")
                    if office.Presentations.Count == 0:
                        office.Quit()
                finally:
                    review_session.automation._end_com(pythoncom)

            with ThreadPoolExecutor(1) as pool:
                pool.submit(close_office).result(timeout=60)
        if server is not None:
            server.should_exit = True
        if server_thread is not None:
            server_thread.join(timeout=30)
        for identity_patch in identity_patches:
            identity_patch.stop()
        asyncio.run(create_schema(False))
    run = {
        "schema": "buddy.operating-cost-run.v1",
        "format": args.format,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "code_commit": git_commit(),
        "machine": {
            "os": platform.platform(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "office": office_version,
        },
        "speech": {
            "replay": "scripted words at the recogniser boundary, one interim hypothesis per word",
            "recognition_delay_ms": 0,
            "word_seconds": WORD_SECONDS,
            "endpoint_seconds": ENDPOINT_SECONDS,
            "pause_seconds": PAUSE_SECONDS,
        },
        "desktop": {
            "partial_growth_chars": agent_loop.PARTIAL_GROWTH_CHARS,
            "max_partial_checks": agent_loop.MAX_PARTIAL_CHECKS,
            "decision_capacity": agent_loop.DECISION_CAPACITY,
            "confirm_mid_sentence": agent_loop.CONFIRM_MID_SENTENCE,
            "confirm_unless_confidence": agent_loop.CONFIRM_UNLESS_CONFIDENCE,
            "guard_mid_sentence": agent_loop.GUARD_MID_SENTENCE,
        },
        "api": {
            "host": "loopback (127.0.0.1), local PostgreSQL",
            "jev_model": JEV_MODEL,
            **api_conditions,
            "routes": dict(sorted(measured.routes.items())) if measured else {},
        },
        "deck": {"slides": len(SLIDES), "saved_actions": len(saved_action_ids())},
    }
    folder = args.output
    (folder / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    (folder / "lines.jsonl").write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in lines_out), encoding="utf-8"
    )
    (folder / "calls.jsonl").write_text(
        "".join(
            json.dumps(row, sort_keys=True) + "\n" for row in (measured.records if measured else [])
        ),
        encoding="utf-8",
    )
    (folder / "desktop.log").write_text(events.text(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
