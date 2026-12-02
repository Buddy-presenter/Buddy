"""A decision that times out after a slide move must not cost the presenter a second move.

The presenter gives a slide command and the slide moves. The next decision call hits the
server's provider deadline. The presenter repeats the command. This runs the real desktop
path: recognized speech enters Present, the rolling context and the agent loop, the real
HTTP client sends each decision to a loopback API whose decisions come from a scripted
provider, and accepted moves run through the transition policy in the real PDF player.
Only the microphone, the session store and the API (with its provider) are substituted.
"""

import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest

from buddy_desktop.presentation_session_service import PresentationSession, SessionState

FIXTURES = Path(__file__).parent / "fixtures/slide_actions"
TIMED_OUT_STATUS = "Decision timed out; Buddy is still listening."
TIMED_OUT_PROPOSAL = "That decision timed out; Buddy is still listening for your next phrase."
STILL_SPEAKING_STATUS = "Waiting for the next stable word…"
SENTENCE_STARTS = {"command": 1, "after": 3, "repeat": 5}


class Api:
    """Loopback stand-in for the Buddy API; each decision comes from a scripted provider."""

    def __init__(self, slide_ids):
        self.slide_ids = list(slide_ids)
        self.decisions = []  # The request payloads, in arrival order.
        self.answers = []  # Provider outcomes, consumed one per decision request.
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _reply(self, status, body=b""):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path.endswith("/candidates/prepare"):
                    self._reply(200, b'{"ready": true}')
                elif self.path.endswith("/agent"):
                    self._reply(200, json.dumps(api.decide(json.loads(payload))).encode())
                else:
                    self._reply(404, b"{}")

            def do_PUT(self):  # The slide image Jev may look at; stored nowhere here.
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self._reply(204)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def decide(self, payload):
        """Answer like the API: a validated provider choice, or its deadline fallback."""
        self.decisions.append(payload)
        outcome = self.answers.pop(0) if self.answers else "stay"
        current = payload["active_slide_id"]
        if outcome == "next_slide":
            target = self.slide_ids[self.slide_ids.index(current) + 1]
            choice = ("next_slide", target, "model", "topic", 0.97, [len(payload["segments"]) - 1])
        elif outcome == "deadline":  # Jev missed its deadline; the API keeps the view.
            choice = ("no_action", current, "fallback", "deadline", None, [])
        else:
            choice = ("no_action", current, "model", "stay", 0.9, [len(payload["segments"]) - 1])
        tool, slide_id, source, reason, confidence, evidence = choice
        return {
            "protocol": payload["protocol"],
            "decision_id": str(uuid4()),
            "session_id": self.path_session,
            "analysis_id": self.analysis_id,
            "state_version": payload["expected_state_version"],
            "active_slide_id": current,
            "context_epoch": payload["context_epoch"],
            "stream_id": payload["stream_id"],
            "sequence": payload["sequence"],
            "input_sha256": "0" * 64,
            "target": {"tool": tool, "slide_id": slide_id, "action_id": None, "region": None},
            "decision_source": source,
            "reason": reason,
            "confidence": confidence,
            "evidence": evidence,
            "elapsed_ms": 2010 if reason == "deadline" else 240,
            "retry_after_ms": None,
        }

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def presenting(desktop_window, qtbot, monkeypatch):
    """A saved PDF session in Present with live suggestions and automatic moves on."""
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    api = Api(slide["slide_id"] for slide in manifest["slides"])
    try:
        window = desktop_window(api.url)
        window.navigation.setCurrentRow(3)
        page = window.present
        page.load_manifest(FIXTURES / "manifest.json")
        qtbot.waitUntil(lambda: not page.executor.busy)
        session = PresentationSession(
            str(uuid4()),
            str(uuid4()),
            str(uuid4()),
            str(uuid4()),
            "active",
            4,
            SessionState(page.executor.manifest.slides[0].slide_id, autonomy_mode="autonomous"),
            datetime.now(UTC),
        )
        api.path_session, api.analysis_id = session.id, session.analysis_version_id
        page._session = session
        page._session_access = lambda: "owner"
        page._agent_session_id = session.id
        page._context_connected = True
        page.microphone._enabled = True  # Only the microphone device itself is substituted.
        monkeypatch.setattr(page.session_events, "bind", lambda *args: None)

        def save(access, previous, state):  # The session store keeps manual state only.
            return replace(previous, state=state, state_version=previous.state_version + 1)

        monkeypatch.setattr(page.session_service, "update", save)
        page.agent_enabled.setChecked(True)
        page.policy_enabled.setChecked(True)
        page._refresh()  # Binds the rolling speech context to this session, as on opening.
        qtbot.waitUntil(lambda: not page.session_runner.busy)
        moves, statuses = [], []
        page.transition_observed.connect(moves.append)
        page.agent.status.connect(statuses.append)  # Every live status the presenter is shown.
        yield page, api, moves, statuses
    finally:
        api.close()


def say(qtbot, page, segment_id, sequence, text, *, final=True):
    """Deliver one recognized hypothesis at the speech-recognition boundary.

    Speech that began before the last context boundary (opening the session, turning
    automatic moves on, a session write) is discarded by design, so it is spoken after it.
    """
    qtbot.waitUntil(
        lambda: time.monotonic_ns() - page.transcript_context._boundary_ns > 700_000_000
    )
    start = float(SENTENCE_STARTS[segment_id])  # Seconds into the talk, per sentence.
    page._speech_transcript(
        {
            "session_id": page._session.id,
            "stream_id": "stream",
            "sequence": sequence,
            "segment_id": segment_id,
            "text": text,
            "final": final,
            "start_seconds": start,
            "end_seconds": start + 0.5,
            "capture_end_ns": time.monotonic_ns(),
            "latency_ms": 20,
        }
    )


def settled(page):
    return (
        not page.agent.runner.busy
        and not page.executor.busy
        and not page.policy_runner.busy
        and page._policy_check is None
        and page._policy_execution is None
        and page._deferred_agent_proposal is None
    )


def assert_timed_out_without_moving(qtbot, page, moves, original, statuses, *, speaking):
    """The presenter sees a recoverable status; nothing moved and nothing was switched off."""
    qtbot.waitUntil(lambda: TIMED_OUT_STATUS in statuses)
    assert page.agent_proposal.text() == TIMED_OUT_PROPOSAL
    # While the sentence is still being spoken, the live status returns to listening for
    # its next words; the timeout stays on the suggestion line.
    shown = STILL_SPEAKING_STATUS if speaking else TIMED_OUT_STATUS
    qtbot.waitUntil(lambda: page.agent_status.text() == shown)
    assert page.agent_enabled.isChecked() and page.policy_enabled.isChecked()
    assert page.policy.enabled and page.policy_undo_button.isEnabled()
    assert [move["decision_id"] for move in moves] == [original]
    assert page.executor.current_index == 1


def assert_repeat_moved_once(qtbot, page, moves, original):
    qtbot.waitUntil(lambda: len(moves) == 2 and settled(page))
    qtbot.wait(300)  # Leave time for any late or duplicated move to surface.
    slides = [slide.slide_id for slide in page.executor.manifest.slides]
    assert len(moves) == 2 and page.executor.current_index == 2
    assert moves[1]["decision_id"] != original
    assert [move["target"].slide_id for move in moves] == slides[1:3]
    assert page.agent_enabled.isChecked() and page.policy.enabled


@pytest.mark.parametrize(
    ("command", "decided_by"),
    [
        ("Go to the next slide.", "device"),  # Clear commands are resolved on the device.
        ("Let us continue with the next slide.", "jev"),  # Contextual wording goes to Jev.
    ],
)
def test_a_timeout_on_the_next_sentence_keeps_one_move_per_request(
    presenting, qtbot, command, decided_by
):
    page, api, moves, statuses = presenting
    slides = [slide.slide_id for slide in page.executor.manifest.slides]
    if decided_by == "jev":
        api.answers.append("next_slide")

    # 1. The command moves the slide once. Buddy then checks the same words once more from
    #    the new slide (#280), telling Jev the move is done; Jev sees nothing left to do.
    say(qtbot, page, "command", 1, command)
    asked = 2 if decided_by == "jev" else 1
    qtbot.waitUntil(lambda: len(moves) == 1 and len(api.decisions) == asked and settled(page))
    assert page.executor.current_index == 1
    original = moves[0]["decision_id"]
    follow_up = api.decisions[-1]
    assert follow_up["done_this_sentence"] == [f"next_slide:{slides[1]}"]
    assert follow_up["active_slide_id"] == slides[1]

    # 2. The next decision call hits the provider deadline.
    api.answers.append("deadline")
    statuses.clear()
    say(qtbot, page, "after", 2, "This is where the numbers get interesting.")
    qtbot.waitUntil(lambda: len(api.decisions) == asked + 1 and settled(page))
    assert api.decisions[-1]["active_slide_id"] == slides[1]
    assert_timed_out_without_moving(qtbot, page, moves, original, statuses, speaking=False)

    # 3. The presenter repeats the command: a new request, decided and applied once.
    if decided_by == "jev":
        api.answers.append("next_slide")
    say(qtbot, page, "repeat", 3, command)
    assert_repeat_moved_once(qtbot, page, moves, original)
    repeat = [d for d in api.decisions[asked + 1 :] if d["latest_utterance"] == command]
    # Jev decides the repeat (asked from slide 2) or the device does; either way the
    # follow-up check after the move asks from slide 3, with the move recorded.
    assert repeat and repeat[-1]["active_slide_id"] == slides[2]
    assert repeat[-1]["done_this_sentence"] == [f"next_slide:{slides[2]}"]


def test_a_timeout_on_the_sentence_that_moved_the_slide_never_moves_it_twice(presenting, qtbot):
    """Continuous listening keeps checking the sentence that already moved the slide."""
    page, api, moves, statuses = presenting
    slides = [slide.slide_id for slide in page.executor.manifest.slides]
    command = "Let us continue with the next slide"
    longer = command + " where our results are"

    # 1. Jev acts on the stable start of the sentence while the presenter keeps talking. The
    #    check Buddy then makes from the new slide (#280) hits the provider deadline.
    api.answers.extend(["next_slide", "deadline"])
    statuses.clear()
    say(qtbot, page, "command", 1, command, final=False)
    say(qtbot, page, "command", 2, command, final=False)  # A second hypothesis: now stable.
    qtbot.waitUntil(lambda: len(moves) == 1 and len(api.decisions) == 2 and settled(page))
    original = moves[0]["decision_id"]
    assert api.decisions[0]["provisional"] is True
    follow_up = api.decisions[1]
    assert follow_up["sentence_start_slide_id"] == slides[0]
    assert follow_up["done_this_sentence"] == [f"next_slide:{slides[1]}"]
    assert follow_up["acted_on_text"] == command
    assert_timed_out_without_moving(qtbot, page, moves, original, statuses, speaking=True)

    # 2. The sentence goes on and ends; Jev, told about the move, keeps the view.
    say(qtbot, page, "command", 3, longer, final=False)
    say(qtbot, page, "command", 4, longer + ".")
    qtbot.waitUntil(lambda: api.decisions[-1]["latest_utterance"] == longer + "." and settled(page))
    qtbot.wait(300)
    assert [move["decision_id"] for move in moves] == [original]
    assert page.executor.current_index == 1
    assert api.decisions[-1]["done_this_sentence"] == [f"next_slide:{slides[1]}"]

    # 3. The presenter repeats the command in a new sentence: decided and applied once.
    api.answers.append("next_slide")
    say(qtbot, page, "repeat", 5, command + ".")
    assert_repeat_moved_once(qtbot, page, moves, original)
    assert any(d["latest_utterance"] == command + "." for d in api.decisions)
