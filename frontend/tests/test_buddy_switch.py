"""The single Buddy switch in Present, and scrolling over drop-downs (#288)."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from buddy_desktop.presentation_session_service import PresentationSession, SessionState

FIXTURES = Path(__file__).parent / "fixtures/slide_actions"


def live_page(desktop_window, qtbot, monkeypatch):
    window = desktop_window()
    window.navigation.setCurrentRow(3)
    page = window.present
    page._agent_tick.stop()
    page.load_manifest(FIXTURES / "manifest.json")
    qtbot.waitUntil(lambda: not page.executor.busy)
    manifest = page.executor.manifest
    session = PresentationSession(
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "active",
        4,
        SessionState(manifest.slides[0].slide_id, autonomy_mode="autonomous"),
        datetime.now(UTC),
    )
    page._session = session
    page._session_access = lambda: "owner"
    page._agent_session_id = session.id
    page._context_connected = True
    monkeypatch.setattr(page.session_events, "bind", lambda *args: None)
    # Session state saves stay in-process; no backend runs in these tests.
    monkeypatch.setattr(page.session_service, "update", lambda _access, previous, _state: previous)
    return page


def test_one_switch_turns_suggestions_and_automatic_moves_on_and_off(
    desktop_window, qtbot, monkeypatch
):
    page = live_page(desktop_window, qtbot, monkeypatch)
    page._update_agent()
    assert page.buddy_toggle.isEnabled() and not page.buddy_toggle.isChecked()
    assert page.buddy_toggle.text() == "Turn on Buddy"
    assert page.agent_enabled.isHidden() and page.policy_enabled.isHidden()

    page.buddy_toggle.click()
    assert page.agent_enabled.isChecked() and page.policy_enabled.isChecked()
    assert page.policy.enabled
    assert page.buddy_toggle.isChecked() and page.buddy_toggle.text() == "Buddy is on"

    # Pausing automatic moves keeps Buddy on and is not undone by the switch.
    page.policy_pause_button.click()
    page._update_agent()
    assert page.agent_enabled.isChecked() and not page.policy_enabled.isChecked()
    assert page.buddy_toggle.isChecked()

    page.buddy_toggle.click()
    assert not page.agent_enabled.isChecked() and not page.policy_enabled.isChecked()
    assert not page.buddy_toggle.isChecked() and page.buddy_toggle.text() == "Turn on Buddy"


def test_switch_finishes_turning_on_moves_once_the_presentation_is_ready(
    desktop_window, qtbot, monkeypatch
):
    page = live_page(desktop_window, qtbot, monkeypatch)
    page._update_agent()
    ready = page._current_local_state
    monkeypatch.setattr(page, "_current_local_state", lambda: None)
    page.buddy_toggle.click()
    assert page.agent_enabled.isChecked() and not page.policy_enabled.isChecked()
    monkeypatch.setattr(page, "_current_local_state", ready)
    page._update_agent()
    assert page.policy_enabled.isChecked() and page.buddy_toggle.isChecked()


def test_switch_is_unavailable_without_a_connected_session(desktop_window):
    page = desktop_window().present
    page._update_agent()
    assert not page.buddy_toggle.isEnabled()
    page.buddy_toggle.click()
    assert not page.agent_enabled.isChecked() and not page.policy_enabled.isChecked()


def test_scrolling_over_a_closed_drop_down_never_changes_it(desktop_window):
    page = desktop_window().present
    for combo in (page.speech_language, page.microphone_device, page.generated_actions):
        combo.addItem("Extra item")
        combo.setCurrentIndex(0)
        wheel = QWheelEvent(
            QPointF(5, 5),
            QPointF(combo.mapToGlobal(QPoint(5, 5))),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(combo, wheel)
        assert combo.currentIndex() == 0
        assert not wheel.isAccepted()  # left for the page to scroll


def test_last_and_middle_slide_resolve_in_the_open_deck(desktop_window, qtbot, monkeypatch):
    import time

    from buddy_desktop.transcript_context import ContextSegment, ContextSnapshot

    page = live_page(desktop_window, qtbot, monkeypatch)
    page.agent_enabled.setChecked(True)
    page.policy_enabled.setChecked(True)
    slides = [slide.slide_id for slide in page.executor.manifest.slides]
    assert len(slides) >= 3

    def target(text):
        context = ContextSnapshot(
            page._session.id,
            4,
            2,
            str(uuid4()),
            "en-US",
            (ContextSegment("a", 1, text, True, 0, 1, time.monotonic_ns()),),
            time.monotonic_ns(),
            True,
        )
        proposal = page._local_navigation_proposal(page._session, context)
        return proposal["target"]["slide_id"] if proposal else None

    assert target("Let's go to the last slide.") == slides[-1]
    assert target("Okay, jump to the middle slide.") == slides[(len(slides) - 1) // 2]
