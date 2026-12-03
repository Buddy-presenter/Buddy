"""End-to-end timings collected on the desktop and sent in batches (#296)."""

from datetime import UTC, datetime
from uuid import uuid4

from PySide6.QtCore import QCoreApplication

from buddy_desktop.presentation_session_service import PresentationSession, SessionState
from buddy_desktop.timing_service import TimingService


def test_local_decisions_are_remembered_and_timings_sent_in_batches(desktop_window, monkeypatch):
    page = desktop_window().present
    session = PresentationSession(
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "active",
        1,
        SessionState("slide-1", autonomy_mode="autonomous"),
        datetime.now(UTC),
    )
    page._session = session
    page._session_access = lambda: "owner"
    monkeypatch.setattr(page, "_local_navigation_proposal", lambda *_: {"decision_id": "d-1"})
    assert page._local_proposal(session, None) == {"decision_id": "d-1"}
    assert "d-1" in page._local_decision_ids
    sent = []
    monkeypatch.setattr(
        TimingService, "send", lambda _self, access, sid, samples: sent.append((sid, samples))
    )
    page._timing_samples = [
        {"path": "local", "view": "mini", "capture_to_drawn_ms": 300} for _ in range(60)
    ]
    page._send_timings()
    for _ in range(50):
        QCoreApplication.processEvents()
        if sent:
            break
    assert sent and sent[0][0] == session.id and len(sent[0][1]) == 50
    assert len(page._timing_samples) == 10


def test_nothing_is_sent_without_a_session(desktop_window, monkeypatch):
    page = desktop_window().present
    sent = []
    monkeypatch.setattr(TimingService, "send", lambda *args: sent.append(args))
    page._timing_samples = [{"path": "model", "view": "window", "capture_to_drawn_ms": 900}]
    page._send_timings()
    assert not sent and len(page._timing_samples) == 1
