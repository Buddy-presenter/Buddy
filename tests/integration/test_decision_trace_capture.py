"""Capture one live decision end to end and join it with ``scripts/decision_trace.py``.

The real desktop window (speech handler, agent loop, transition policy and Qt PDF player)
talks over HTTP to the real API, PostgreSQL and decision tracer. Only these boundaries are
substituted: the identity provider, the speech recognizer (a final transcript event is fed
to the same handler Deepgram's results reach), the rendered slide images (authored PNGs)
and the Langfuse endpoint (the exact OTLP bodies ``DecisionTracer`` posts are kept).

Without a key, the decider is a scripted stand-in and the test checks the join. With
``TYPESAFE_API_KEY`` and ``BUDDY_DECISION_TRACE_OUTPUT`` set, real Jev decides and the
sample traces in ``docs/traces/`` are rewritten (see docs/decision-traces.md).
"""

import json
import logging
import os
import time
from contextlib import suppress
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from runpy import run_path
from threading import Thread
from uuid import uuid4

import httpx
import pytest
from backend.tests.api.test_authorization import private_api as private_api
from backend.tests.api.test_authorization import ready_session_api as ready_session_api
from backend.tests.api.test_presentation_agent import agent_api as agent_api
from backend.tests.support.database import database_settings as database_settings

from buddy_api.agent_provider import AgentSettings, JevDecisionProvider, Selection
from buddy_api.app import decision_providers
from buddy_api.decision_tracing import DecisionTracer
from buddy_api.presentation_agent import AgentRuntime
from buddy_desktop.presentation_session_service import parse_snapshot

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "frontend/tests/fixtures/slide_actions"
TRACE = run_path(str(ROOT / "scripts/decision_trace.py"))
DESKTOP_LOGGERS = ("buddy_desktop.agent_loop", "buddy_desktop.present_widget")
DESKTOP_PREFIXES = ("presentation_latency ", "presentation_policy ", "presentation_speech ")
# Synthetic speech about the second slide of the synthetic deck ("Synthetic revenue slide
# with a highlighted result"), said while the first slide is shown. No navigation words,
# so the desktop does not resolve it locally and the decider has to choose.
SPEECH = "Our revenue this quarter came in well above plan."
SCENARIOS = {
    # Production Jev settings.
    "success-topic-move": {"speech": SPEECH, "jev_deadline": None},
    # The same request with Jev given 20 ms instead of 2 s, so the real provider call hits
    # its deadline and the server answers with its no-action fallback.
    "failure-jev-deadline": {"speech": SPEECH, "jev_deadline": 0.02},
    # A preview of a later topic: the presenter is still on the title slide.
    "preview-sentence": {
        "speech": "Before we get to the revenue numbers, let me finish with this title.",
        "jev_deadline": None,
    },
}


class ScriptedDecider:
    """Stands in for Jev without a key: picks the first slide move it is offered."""

    async def select(self, passage):
        options = passage["options"]
        choice = next(
            i for i, o in enumerate(options) if i and o["tool"] in {"next_slide", "go_to_slide"}
        )
        return Selection(
            choice=f"c{choice}",
            reason="topic",
            confidence=0.9,
            evidence=(passage["latest_segment"],),
        )

    async def aclose(self):
        pass


class _Lines(logging.Handler):
    """The desktop's own log format, keeping only the content-free decision events."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        self.lines: list[str] = []

    def emit(self, record):
        message = record.getMessage()
        if message.startswith(DESKTOP_PREFIXES):
            self.lines.append(self.format(record))


def _bridge(client):
    """Serve the in-process API on a real local port for the desktop's HTTP client."""

    class Handler(BaseHTTPRequestHandler):
        def _forward(self):
            length = int(self.headers.get("Content-Length") or 0)
            response = client.request(
                self.command,
                self.path,
                content=self.rfile.read(length) if length else None,
                headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
            )
            self.send_response(response.status_code)
            for key, value in response.headers.items():
                if key.lower() not in {"content-length", "transfer-encoding"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(response.content)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server


def capture(client, ids, desktop_window, qtbot, capsys, *, decider, speech=SPEECH):
    """Run one spoken decision through the desktop and API; return the raw records."""
    client.app.state.presentation_agent = decider
    spans: list[dict] = []

    def langfuse(request):
        spans.append(json.loads(request.content))
        return httpx.Response(200, json={})

    client.app.state.decision_tracer = DecisionTracer(
        "capture-public",
        "capture-secret",
        "https://langfuse.invalid",
        client=httpx.AsyncClient(transport=httpx.MockTransport(langfuse)),
    )
    headers = {"Authorization": "Bearer owner"}
    path = f"/api/v1/sessions/{ids['sessions']}"
    original = client.get(path, headers=headers).json()["data"]
    opted_in = client.patch(
        path + "/state",
        headers=headers,
        json={**original["state"], "expected_state_version": 4, "autonomy_mode": "autonomous"},
    )
    assert opted_in.status_code == 200, opted_in.text
    session = parse_snapshot(opted_in.json())
    lines = _Lines()
    levels = {name: logging.getLogger(name).level for name in DESKTOP_LOGGERS}
    for name in DESKTOP_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)  # As the packaged app does.
    logging.getLogger().addHandler(lines)
    server = _bridge(client)
    try:
        window = desktop_window(f"http://127.0.0.1:{server.server_port}", request_timeout=5)
        window.navigation.setCurrentRow(3)
        page = window.present
        page.load_manifest(FIXTURES / "manifest.json")
        qtbot.waitUntil(lambda: not page.executor.busy)
        source = page.executor.manifest
        # Authored PNGs stand in for rendering only; slide, session and source IDs and all
        # decision, check and state operations use the real saved contracts.
        slides = tuple(replace(source.slides[0], slide_id=s) for s in ("slide-a", "slide-b"))
        page.executor.manifest = replace(
            source,
            deck_id=session.deck_id,
            render_id="fixture-render-v1",
            slides=slides,
            account_bound=True,
        )
        page.surface.commit(slides[0], page.surface._image, slides[0].full)
        page.session_events.bind = lambda *args: None
        page._session, page._session_access = session, lambda: "owner"
        page._agent_session_id = session.id
        page._context_connected = True
        page.microphone._enabled = True
        page.agent_enabled.setChecked(True)
        page.policy_enabled.setChecked(True)
        language = str(page.speech_language.currentData())
        page.transcript_context.bind(session.id, session.state_version, language)
        capsys.readouterr()  # Only this decision's backend output from here on.
        qtbot.wait(1600)  # The presenter speaks for 1.5 s after the session connected.
        page._speech_transcript(
            {
                "session_id": session.id,
                "stream_id": str(uuid4()),
                "sequence": 1,
                "segment_id": "segment-1",
                "text": speech,
                "final": True,
                "start_seconds": 0.0,
                "end_seconds": 1.5,
                "capture_end_ns": time.monotonic_ns(),
                "latency_ms": 120,
            }
        )
        qtbot.waitUntil(
            lambda: any("event=player_state" in line for line in lines.lines), timeout=15000
        )
        qtbot.waitUntil(lambda: bool(spans), timeout=5000)
        qtbot.waitUntil(lambda: not page.executor.busy and not page.session_runner.busy)
        final_slide = page._current_local_state().active_slide_id
    finally:
        logging.getLogger().removeHandler(lines)
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
        server.shutdown()
        server.server_close()
    backend = [
        line
        for line in capsys.readouterr().out.splitlines()
        if '"event":"presentation_agent_decision"' in line
    ]
    assert len(backend) == 1, backend
    return {
        "decision_id": json.loads(backend[0])["decision_id"],
        "desktop": lines.lines,
        "backend": backend,
        "langfuse": spans,
        "final_slide": final_slide,
    }


def write(records, folder: Path):
    """Keep the raw records and the joined trace exactly as the exporter produces it."""
    folder.mkdir(parents=True, exist_ok=True)
    files = [folder / "desktop.log", folder / "backend.log", folder / "langfuse-otlp.jsonl"]
    texts = {
        files[0]: "".join(line + "\n" for line in records["desktop"]),
        files[1]: "".join(line + "\n" for line in records["backend"]),
        files[2]: "".join(json.dumps(s, sort_keys=True) + "\n" for s in records["langfuse"]),
    }
    for path, text in texts.items():
        path.write_text(text, encoding="utf-8", newline="\n")  # Same bytes on every OS.
    trace = TRACE["build"](records["decision_id"], files)
    (folder / "trace.json").write_text(
        json.dumps(trace, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    (folder / "trace.md").write_text(TRACE["markdown"](trace), encoding="utf-8", newline="\n")
    return trace


@pytest.mark.postgres
def test_one_decision_joins_desktop_backend_langfuse_and_player_state(
    agent_api, desktop_window, qtbot, capsys, tmp_path, monkeypatch
):
    client, ids, _ = agent_api
    # Spoken words go to the desktop log by default (#300); with BUDDY_LOG_SPEECH=0 they never
    # appear anywhere, which is what this privacy check proves end to end.
    import buddy_desktop.agent_loop as agent_loop

    monkeypatch.setattr(agent_loop, "LOG_SPEECH", False)
    # Production's Jev-only configuration, with the scripted stand-in deciding.
    settings = AgentSettings("", jev_api_key="test-key", candidate_mode="direct_current")
    records = capture(
        client,
        ids,
        desktop_window,
        qtbot,
        capsys,
        decider=AgentRuntime(settings, ScriptedDecider()),
    )
    trace = write(records, tmp_path)
    assert trace["verdict"] == "applied"
    assert trace["missing"] == []
    assert all(check["ok"] for check in trace["checks"]), trace["checks"]
    assert trace["decision"]["confidence"] == 0.9  # Only the Langfuse span carries it.
    assert trace["executed"] == {
        "tool": trace["decision"]["tool"],
        "action": None,
        "outcome": "completed",
        "source_format": "pdf",
    }
    assert trace["player_state"]["slide"] == records["final_slide"] == "slide-b"
    assert trace["player_state"]["view"] == "slide"
    # The server and Langfuse never see the words, whatever the desktop log setting.
    server = "\n".join([*records["backend"], json.dumps(records["langfuse"])])
    assert SPEECH not in server and "revenue" not in server.lower()
    desktop = "\n".join(records["desktop"])
    assert SPEECH not in desktop and "revenue" not in desktop.lower()


@pytest.mark.postgres
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_record_sample_trace_with_real_jev(scenario, agent_api, desktop_window, qtbot, capsys):
    output, key = os.environ.get("BUDDY_DECISION_TRACE_OUTPUT"), os.environ.get("TYPESAFE_API_KEY")
    if not output or not key:
        pytest.skip("Set BUDDY_DECISION_TRACE_OUTPUT and TYPESAFE_API_KEY to record samples.")
    client, ids, _ = agent_api
    # Production's Jev-only configuration (BUDDY_JEV_API_KEY set, Cohere unused).
    settings = AgentSettings("", jev_api_key=key.strip(), candidate_mode="direct_current")
    deadline = SCENARIOS[scenario]["jev_deadline"]
    if deadline is None:
        decider = AgentRuntime(settings, *decision_providers(settings, None))
    else:
        jev = JevDecisionProvider(key.strip(), threshold=settings.jev_confidence, deadline=deadline)
        decider = AgentRuntime(settings, jev, {"jev": jev})
    records = capture(
        client,
        ids,
        desktop_window,
        qtbot,
        capsys,
        decider=decider,
        speech=SCENARIOS[scenario]["speech"],
    )
    trace = write(records, Path(output) / scenario)
    assert trace["missing"] == []
