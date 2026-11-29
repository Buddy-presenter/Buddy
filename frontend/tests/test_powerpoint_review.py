import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from frontend.tests.test_review import analysis_payload
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QPushButton

import buddy_desktop.review_widget as widgets
from buddy_desktop.auth import Tokens
from buddy_desktop.powerpoint_contract import PowerPointError, PresentationInfo
from buddy_desktop.powerpoint_generated import generated_action
from buddy_desktop.powerpoint_session_binding import PowerPointSessionBinding
from buddy_desktop.present_widget import saved_action_eligible
from buddy_desktop.review_service import DownloadedPowerPoint, ReviewService, parse_analysis
from buddy_desktop.services import ServiceError


class FakeSession:
    """Stand-in signed-in session: same token fields and fresh_access as AccountSession."""

    def __init__(self, tokens, cancelled):
        self.tokens, self.cancelled = tokens, cancelled

    def fresh_access(self, margin=60):
        return self.tokens.access


KINDS = (
    "highlight_region",
    "draw_rectangle",
    "draw_oval",
    "draw_underline",
    "draw_arrow",
    "callout",
    "draw_line",
    "filled_rectangle",
    "filled_oval",
    "text_box",
    "draw_rounded_rectangle",
    "draw_diamond",
    "draw_triangle",
    "draw_hexagon",
    "draw_star",
    "zoom_region",
)


def powerpoint_payload(content=b"PK-synthetic-source", *, usable=True, kind="highlight_region"):
    deck, payload = analysis_payload(source_sha256=hashlib.sha256(content).hexdigest())
    data, inputs = payload["data"], payload["data"]["inputs"]
    data["source_format"] = "pptx"
    data["publication"] = "published"
    inputs.update(
        source_format="pptx",
        schema_version="buddy.powerpoint.analysis.v2",
        catalog_version="powerpoint-2",
        office_safe=True,
        display_profile="windows-powerpoint-2",
        validator_version="powerpoint-executor-2",
        renderer_version="desktop-powerpoint-2",
    )
    manifest = inputs["manifest"]
    manifest.update(source_format="pptx", version="powerpoint-2")
    manifest["slides"][0].update(
        native_slide_id=256,
        source={"width": 960, "height": 540, "units": "slide_points", "origin": "top_left"},
    )
    manifest["slides"][0].pop("raster")
    result = data["slides"][0]["actions"][0]
    action = result["action"]
    action.update(source_format="pptx", version="powerpoint-2", type=kind)
    action["params"]["text"] = "Measured results" if kind in {"callout", "text_box"} else ""
    if kind == "zoom_region":
        action["params"]["source_shape_id"] = 2
    state = "validated" if usable else "needs-review"
    result.update(
        state=state,
        usable=usable,
        validation={
            "source_format": "pptx",
            "schema_version": "buddy.validation.v1",
            "validation_id": str(uuid4()),
            "analysis_id": data["id"],
            "analysis_sha256": data["analysis_sha256"],
            "instance_id": action["instance_id"],
            "action_sha256": hashlib.sha256(
                json.dumps(action, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "state": state,
            "reasons": [] if usable else ["powerpoint_runtime_requires_windows_office"],
            "evidence": [{"id": str(uuid4()), "kind": "report", "sha256": "b" * 64}],
            "runtime_version": "16.0.12345",
            # Unusable fixtures are execution results that still await a visual check.
            "validator_version": "desktop-preflight-1" if usable else "powerpoint-executor-2",
            "validation_kind": "visual" if usable else "execution",
            "semantic_verified": usable,
            "runtime_platform": "win32",
            "renderer_version": "desktop-powerpoint-2",
            "display_profile": "wide-1x" if usable else "windows-powerpoint-2",
        },
    )
    return deck, payload


def test_saved_powerpoint_review_routes_verified_binding_to_present(desktop_window, monkeypatch):
    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content)
    analysis = parse_analysis(payload, deck)
    info = PresentationInfo("C:/saved/deck.pptx", "deck.pptx", 1, 1, 77, 256, 960, 540)
    binding = PowerPointSessionBinding.create(analysis, content, info)
    window = desktop_window()
    window.account.account_id = str(uuid4())
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    review = window.review
    review.source_format = "pptx"
    review.deck_id = deck
    review.analysis = analysis
    review._pptx_session = SimpleNamespace(binding=binding, cancelled=Event(), close=lambda: None)
    routed = []
    monkeypatch.setattr(window.present, "bind_saved_powerpoint", routed.append)
    assert review.present_powerpoint.parentWidget() is review.open_powerpoint.parentWidget()
    review.present_powerpoint.setEnabled(True)
    review.present_powerpoint.click()
    assert routed == [binding]
    assert window.navigation.currentRow() == 3


def test_checks_are_automatic_with_no_manual_run_controls(desktop_window):
    """Both formats check automatically; only a failed check offers Check again."""
    window = desktop_window()
    review = window.review
    deck = uuid4()
    for source_format in ("pptx", "pdf"):
        review.set_deck(deck, "Fixture", source_format=source_format)
        assert review.visual_qa_button.isHidden()  # until a failed check is selected
        assert review.visual_qa_all_button.isHidden()
        assert review.visual_qa_correct.isHidden()
        assert review.desktop_banner.isHidden()
        assert review.check_overlay.isHidden()


@pytest.mark.parametrize("choice", ["countdown", "not_now"])
def test_powerpoint_checks_start_automatically_after_a_visible_countdown(
    desktop_window, monkeypatch, qtbot, choice
):
    import buddy_desktop.check_overlay as check_overlay
    import buddy_desktop.review_widget as review_widget
    from buddy_desktop.preflight_service import PreflightService
    from buddy_desktop.review_service import ReviewService

    monkeypatch.setattr(review_widget, "AUTO_CHECKS", True)
    monkeypatch.setattr(check_overlay, "COUNTDOWN_SECONDS", 1)
    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, usable=False)
    pending = parse_analysis(payload, deck)
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: pending)
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda *_args: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    seen = []
    monkeypatch.setattr(
        PreflightService,
        "run_on_desktop",
        lambda _self, analysis_id, instance_id, *_a, **_k: (
            seen.append(instance_id) or dict(state="validated", instance_id=instance_id)
        ),
    )
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    window.navigation.setCurrentRow(2)
    review = window.review
    review.set_deck(deck, "Deck.pptx", "processing", "pptx")
    overlay = review.check_overlay
    # The user is told first: a countdown with Start now / Not now.
    qtbot.waitUntil(lambda: not overlay.isHidden())
    assert overlay.parentWidget() is window
    assert "don't use the mouse or keyboard" in overlay.message.text()
    assert not overlay.later.isHidden() and not overlay.start_now.isHidden()
    assert "Starting in" in overlay.step.text()
    if choice == "not_now":
        overlay.later.click()
        assert overlay.isHidden() and seen == []
        # Not announced again for this deck in this session.
        review.maybe_auto_check()
        assert overlay.isHidden() and not review.desktop_banner.isHidden()
        return
    # Without any input, the check starts on its own when the countdown ends.
    qtbot.waitUntil(lambda: bool(seen), timeout=5000)
    qtbot.waitUntil(lambda: not review.runner.busy and overlay.isHidden(), timeout=5000)
    assert seen == [pending.slides[0].actions[0].instance_id]


def test_library_opens_review_for_a_powerpoint_processed_this_session(desktop_window, monkeypatch):
    import buddy_desktop.review_widget as review_widget
    from buddy_desktop.library_service import CheckProgress, DeckSummary, ProcessingDetail

    monkeypatch.setattr(review_widget, "AUTO_CHECKS", True)
    window = desktop_window()
    opened = []
    monkeypatch.setattr(window, "_open_review", lambda *args: opened.append(args))
    deck = DeckSummary(
        uuid4(),
        "Deck.pptx",
        datetime.now(UTC),
        "ready",
        1,
        "pptx",
        False,
        ProcessingDetail(
            None,
            "review_ready",
            None,
            100,
            1,
            None,
            False,
            False,
            CheckProgress(3, 0, 0, True, True, "desktop"),
        ),
    )
    window.library.desktop_check_needed.emit(deck)
    assert opened == [(deck.id, "Deck.pptx", "ready", "pptx")]
    # Never while presenting.
    opened.clear()
    window.navigation.setCurrentRow(3)
    window.library.desktop_check_needed.emit(deck)
    assert opened == []


def test_powerpoint_check_banner_and_do_not_touch_overlay(desktop_window, monkeypatch, qtbot):
    from buddy_desktop.preflight_service import PreflightService
    from buddy_desktop.review_service import ReviewService

    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, usable=False)
    pending = parse_analysis(payload, deck)
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: pending)
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda *_args: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    window.navigation.setCurrentRow(2)
    review = window.review
    review.set_deck(deck, "Deck.pptx", "processing", "pptx")
    qtbot.waitUntil(lambda: not review.runner.busy and review.analysis is not None)
    # A PowerPoint deck with unchecked actions asks the owner to check on this PC.
    assert not review.desktop_banner.isHidden()
    assert "don't use the mouse or keyboard" in review.desktop_banner_text.text()
    assert not review.check_poll.isActive()
    release, seen = Event(), []

    def run_on_desktop(_self, analysis_id, instance_id, source, **options):
        seen.append((instance_id, source, options["profile"]))
        if not release.wait(5):
            raise TimeoutError("check was not released")
        return dict(state="validated", instance_id=instance_id)

    monkeypatch.setattr(PreflightService, "run_on_desktop", run_on_desktop)
    review.desktop_check_button.click()
    # While checking, a full-window notice asks the user not to touch anything.
    qtbot.waitUntil(lambda: bool(seen))
    overlay = review.check_overlay
    assert not overlay.isHidden() and overlay.parentWidget() is window
    assert "don't use the mouse or keyboard" in overlay.message.text()
    assert review.desktop_banner.isHidden() and seen[0][1] == content
    release.set()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert overlay.isHidden()
    assert "1 Ready" in review.visual_qa_status.text()


def test_legacy_zoom_proof_does_not_authorize_the_new_fitted_view():
    deck, payload = powerpoint_payload(kind="zoom_region")
    validation = payload["data"]["slides"][0]["actions"][0]["validation"]
    validation["validator_version"] = "powerpoint-executor-2"
    validation["display_profile"] = "windows-powerpoint-2"
    del validation["semantic_verified"]
    del validation["validation_kind"]
    action = parse_analysis(payload, deck).slides[0].actions[0]
    assert not action.usable
    assert "visual_verification_required" in action.reasons


def test_powerpoint_review_preserves_independent_visual_verification():
    deck, payload = powerpoint_payload(kind="highlight_region")
    result = payload["data"]["slides"][0]["actions"][0]
    result["validation"]["validation_kind"] = "visual"
    result["validation"]["semantic_verified"] = True
    result["semantic_verified"] = True
    action = parse_analysis(payload, deck).slides[0].actions[0]
    assert action.usable and action.semantic_verified
    assert action.validation_kind == "visual"


def test_powerpoint_execution_proof_alone_is_not_live_ready():
    """#53: PowerPoint now has its own visual check, so execution alone never suffices."""
    deck, payload = powerpoint_payload(usable=False, kind="highlight_region")
    result = payload["data"]["slides"][0]["actions"][0]
    result.update(state="validated", usable=False)
    inputs = payload["data"]["inputs"]
    result["validation"].update(
        state="validated",
        validation_kind="execution",
        semantic_verified=False,
        reasons=[],
        validator_version=inputs["validator_version"],
        display_profile=inputs["display_profile"],
    )
    action = parse_analysis(payload, deck).slides[0].actions[0]
    assert action.state == "validated"
    assert not action.usable and not action.semantic_verified
    assert not saved_action_eligible("pptx", action)
    # A server claiming execution-only proof is usable is rejected as inconsistent.
    result["usable"] = True
    with pytest.raises(ValueError):
        parse_analysis(payload, deck)


def test_pdf_saved_actions_still_require_semantic_verification():
    deck, payload = analysis_payload()
    result = payload["data"]["slides"][0]["actions"][0]
    result.update(state="validated", usable=False, semantic_verified=False)
    result["validation"] = None
    action = parse_analysis(payload, deck).slides[0].actions[0]
    assert not saved_action_eligible("pdf", action)


@pytest.mark.parametrize("state", ["candidate", "rejected", "needs-review"])
def test_manual_approval_makes_supported_action_ready_without_changing_validation(state):
    deck, payload = analysis_payload()
    action = parse_analysis(payload, deck).slides[0].actions[0]
    approved = replace(
        action,
        state=state,
        usable=True,
        semantic_verified=False,
        validation_kind="execution",
        manual_approved=True,
        reasons=(),
    )
    assert saved_action_eligible("pdf", approved)

    stale = replace(approved, state="stale", reasons=("stale_source",))
    assert not saved_action_eligible("pdf", stale)


@pytest.mark.parametrize("kind", KINDS)
def test_powerpoint_review_all_actions_map_to_the_typed_real_executor(kind):
    deck, payload = powerpoint_payload(kind=kind)
    analysis = parse_analysis(payload, deck)
    slide, action = analysis.slides[0], analysis.slides[0].actions[0]
    assert analysis.source_format == "pptx" and slide.native_slide_id == 256
    assert action.usable and action.semantic_verified and action.runtime_version == "16.0.12345"
    target = PresentationInfo("test.pptx", "test.pptx", 1, 1, 123, 256, 960, 540)
    command = generated_action(
        action.raw,
        target,
        deck_id=str(deck),
        render_id=analysis.render_id,
        slide_id=slide.slide_id,
        native_slide_id=256,
        width=960,
        height=540,
    )
    assert command.kind == kind
    command.validate()
    if kind in {"draw_arrow", "draw_line"}:
        assert command.points == ((10, 20), (40, 60)) and command.region is None
    else:
        assert command.region.width == 30


def test_saved_slide_size_tolerates_powerpoint_rounding():
    deck, payload = powerpoint_payload(kind="highlight_region")
    analysis = parse_analysis(payload, deck)
    slide, action = analysis.slides[0], analysis.slides[0].actions[0]
    # A 13.333-inch slide is stored as 959.976 pt; PowerPoint reports it as 960.
    target = PresentationInfo("test.pptx", "test.pptx", 1, 1, 123, 256, 960, 540)
    arguments = dict(
        deck_id=str(deck),
        render_id=analysis.render_id,
        slide_id=slide.slide_id,
        native_slide_id=256,
    )
    generated_action(action.raw, target, width=959.9759842519685, height=540, **arguments)
    # A genuinely different slide size is still refused.
    with pytest.raises(PowerPointError, match="does not match"):
        generated_action(action.raw, target, width=959.5, height=540, **arguments)


@pytest.mark.parametrize(
    "change",
    [
        "pdf_input",
        "pdf_action",
        "missing_runtime",
        "missing_validation",
        "wrong_profile",
        "unvalidated_usable",
        "pixel_plane",
        "missing_native_id",
        "hash_changed",
    ],
)
def test_powerpoint_review_rejects_mixed_formats_and_false_validation_claims(change):
    deck, payload = powerpoint_payload()
    data = payload["data"]
    item = data["slides"][0]["actions"][0]
    if change == "pdf_input":
        data["inputs"]["source_format"] = "pdf"
    elif change == "pdf_action":
        item["action"]["source_format"], item["action"]["version"] = "pdf", "1.1"
    elif change == "missing_runtime":
        item["validation"]["runtime_version"] = None
    elif change == "missing_validation":
        item["validation"] = None
    elif change == "wrong_profile":
        data["inputs"]["display_profile"] = item["validation"]["display_profile"] = "wide-1x"
    elif change == "unvalidated_usable":
        item["state"] = item["validation"]["state"] = "needs-review"
    elif change == "pixel_plane":
        data["inputs"]["manifest"]["slides"][0]["source"]["units"] = "source_pixels"
    elif change == "missing_native_id":
        data["inputs"]["manifest"]["slides"][0].pop("native_slide_id")
    else:
        item["action"]["params"]["region"]["x"] += 1
    with pytest.raises((ValueError, KeyError, TypeError)):
        parse_analysis(payload, deck)


def test_pdf_review_rejects_powerpoint_coordinates():
    deck, payload = analysis_payload()
    payload["data"]["inputs"]["manifest"]["slides"][0]["source"]["units"] = "slide_points"
    with pytest.raises(ValueError):
        parse_analysis(payload, deck)


@pytest.mark.parametrize("kind", ["highlight_region", "zoom_region"])
def test_pptx_review_is_explicit_and_clears_private_session(
    desktop_window, monkeypatch, qtbot, kind
):
    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, kind=kind)
    analysis = parse_analysis(payload, deck)
    monkeypatch.setattr(
        ReviewService,
        "analysis",
        lambda _self, _id, source_format: analysis if source_format == "pptx" else None,
    )
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda _self, _id, source_format: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    calls = []

    # External Office boundary; the actual Office executor has a separate opt-in matrix.
    class Session:
        def __init__(self):
            self.cancelled = Event()

        def open(self, raw, saved, index):
            assert raw == content and saved.source_format == "pptx"
            calls.append("open")
            image = QImage(1280, 720, QImage.Format.Format_RGB32)
            image.fill(QColor("white"))
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice

            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            return SimpleNamespace(png=bytes(data))

        def apply(self, action, saved, index):
            assert action.usable
            calls.append("apply")
            return self.open(content, saved, index)

        def reset_zoom(self, index, slide):
            calls.append("reset_zoom")
            return self.open(content, analysis, index)

        def close(self):
            calls.append("close")

    monkeypatch.setattr(widgets, "PowerPointReviewSession", Session)
    monkeypatch.setattr(widgets, "sys", SimpleNamespace(platform="win32"))
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    review = window.review
    review.set_deck(deck, "Quarterly results.pptx", "review_ready", "pptx")
    review.activate(True)
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert calls == [] and review.open_powerpoint.isEnabled()
    assert not review.run_powerpoint.isEnabled()
    assert "PowerPoint slide points" in review.action_detail.toPlainText()
    review.open_powerpoint.click()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert review.run_powerpoint.isEnabled() and calls == ["open"]
    assert not review.image.isNull()
    review.run_powerpoint.click()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert calls[:2] == ["open", "apply"]
    assert "action completed" in review.notice.text()
    assert review.reset_powerpoint_zoom.isEnabled()
    review.reset_powerpoint_zoom.click()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert calls[-2:] == ["reset_zoom", "open"]
    window.account.session.tokens = None
    window.account.session_changed.emit()
    assert review.pdf_content is None and review.analysis is None and review._pptx_session is None
    qtbot.waitUntil(lambda: not review.cleanup_runner.busy)
    assert calls[-1] == "close"


def test_powerpoint_runtime_failure_remains_inspectable(desktop_window, monkeypatch, qtbot):
    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, usable=False)
    analysis = parse_analysis(payload, deck)
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: analysis)
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda *_args: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    review = window.review
    review.set_deck(deck, "Review source.pptx", "review_ready", "pptx")
    review.activate(True)
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert "runtime_requires_windows_office" in review.action_detail.toPlainText()
    assert not review.run_powerpoint.isEnabled()
    assert review.analysis.presentation_summary.text == "Overall summary"


@pytest.mark.parametrize("width,height", [(800, 600), (1360, 1000)])
def test_powerpoint_review_visual_layout(
    desktop_window, monkeypatch, qtbot, qapp, request, width, height
):
    import os
    from dataclasses import replace
    from pathlib import Path

    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    from buddy_desktop.visuals import apply_theme

    original_style, original_palette, original_font = qapp.styleSheet(), qapp.palette(), qapp.font()

    def restore_theme():
        qapp.setStyleSheet(original_style)
        qapp.setPalette(original_palette)
        qapp.setFont(original_font)

    request.addfinalizer(restore_theme)
    apply_theme(qapp)

    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, usable=False)
    analysis = parse_analysis(payload, deck)
    slide = analysis.slides[0]
    analysis = replace(
        analysis,
        slides=(
            replace(
                slide,
                actions=tuple(
                    replace(slide.actions[0], instance_id=f"layout-{i}") for i in range(8)
                ),
            ),
        ),
    )
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: analysis)
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda *_args: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    window = desktop_window()
    window.resize(width, height)
    window.account.session = FakeSession(
        tokens=Tokens("synthetic-token", "synthetic-refresh", time.monotonic() + 3600),
        cancelled=Event(),
    )
    window.account.session_changed.emit()
    window.navigation.setCurrentRow(2)
    window.review.set_deck(deck, "Quarterly results.pptx", "review_ready", "pptx")
    qtbot.waitUntil(lambda: not window.review.runner.busy)
    qtbot.wait(80)
    table = window.review.action_table
    assert table.verticalScrollBar().maximum() == 0
    assert table.height() >= sum(table.rowHeight(i) for i in range(table.rowCount()))
    for row in range(table.rowCount()):
        button = table.cellWidget(row, 3)
        assert table.columnWidth(3) >= button.sizeHint().width()
        assert table.rowHeight(row) >= button.sizeHint().height()
    scroll = window.pages.currentWidget()
    target_button = table.cellWidget(3, 3)
    scroll.ensureWidgetVisible(target_button)
    qtbot.wait(20)
    previous_scroll = scroll.verticalScrollBar().value()
    QTest.wheelEvent(
        window.windowHandle(),
        target_button.mapTo(window, target_button.rect().center()),
        QPoint(0, -120),
    )
    qtbot.wait(20)
    assert scroll.verticalScrollBar().value() > previous_scroll
    assert not window.review.content.isHidden()
    assert window.review.open_powerpoint.geometry().right() < window.review.content.width()
    assert window.review.run_powerpoint.geometry().right() < window.review.content.width()
    assert (
        window.review.run_powerpoint.geometry().top()
        > window.review.open_powerpoint.geometry().bottom()
    )
    window.review.open_powerpoint.setFocus()
    qtbot.wait(20)
    evidence = os.environ.get("BUDDY_VISUAL_EVIDENCE_DIR")
    if evidence:
        folder = Path(evidence)
        folder.mkdir(parents=True, exist_ok=True)
        image = folder.parent / "office/960-highlight_region/before_image.png"
        if image.is_file():
            window.review.image = QImage(str(image))
            window.review._display_page()
            qtbot.wait(50)
        assert window.grab().save(str(folder / f"powerpoint-review-{width}x{height}.png"))
        window.pages.currentWidget().ensureWidgetVisible(table.cellWidget(4, 3))
        qtbot.wait(50)
        assert window.grab().save(str(folder / f"powerpoint-actions-{width}x{height}.png"))


def test_real_office_indexed_png_is_decoded_and_invalid_previews_are_rejected(qapp):
    from pathlib import Path

    from buddy_desktop.review_widget import powerpoint_image

    png = (Path(__file__).parent / "fixtures/powerpoint/indexed-preview.png").read_bytes()
    image = powerpoint_image(png)
    assert not image.isNull() and (image.width(), image.height()) == (1280, 720)
    with pytest.raises(ServiceError):
        powerpoint_image(b"not a PNG")


def test_private_review_reopens_an_ended_show_and_rechecks_source(monkeypatch):
    import buddy_desktop.powerpoint_review as sessions
    from buddy_desktop.powerpoint_contract import PowerPointError, PowerPointFrame

    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content)
    analysis = parse_analysis(payload, deck)
    info = PresentationInfo("test.pptx", "test.pptx", 1, 1, 123, 256, 960, 540)

    class Automation:
        launches = 0
        current = None

        def launch(self, path):
            self.launches += 1
            self.current = info

        def status(self, path):
            return self.current

        def preview(self, target):
            return PowerPointFrame(target, b"preview")

        def execute(self, action):
            assert action.kind == "reset_zoom"
            return SimpleNamespace(info=info)

        def _process_probe(self):
            return False

    automation = Automation()
    monkeypatch.setattr(sessions, "PowerPointAutomation", lambda: automation)
    session = sessions.PowerPointReviewSession()
    try:
        session.open(content, analysis, 0)
        automation.current = None  # Presenter ended the external slideshow.
        session.open(content, analysis, 0)
        assert automation.launches == 2
        session.path.write_bytes(b"modified-source")
        with pytest.raises(PowerPointError, match="source has changed"):
            session.open(content, analysis, 0)
        assert automation.launches == 2
    finally:
        session.close()


def test_pending_powerpoint_review_does_not_download_the_source(desktop_window, monkeypatch, qtbot):
    def pending(*_args):
        raise ServiceError("No saved analysis is available for this presentation yet.")

    def unexpected_download(*_args):
        pytest.fail("A pending PowerPoint analysis must not trigger a source download")

    monkeypatch.setattr(ReviewService, "analysis", pending)
    monkeypatch.setattr(ReviewService, "source", unexpected_download)
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    review = window.review
    review.set_deck(uuid4(), "Still processing.pptx", "processing", "pptx")
    review.activate(True)
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert "processing is still running" in review.notice.text()
    assert not review.content.isHidden()
    assert not review.open_powerpoint.isEnabled()


def test_powerpoint_source_download_uses_a_transfer_timeout(monkeypatch):
    import buddy_desktop.review_service as transport
    from buddy_desktop.config import AppConfig

    timeouts = []

    class Opener:
        def open(self, request, *, timeout):
            timeouts.append(timeout)
            raise OSError("synthetic network failure")

    monkeypatch.setattr(transport, "build_opener", lambda *_args: Opener())
    service = ReviewService(AppConfig("http://127.0.0.1:8000", 5), "token")
    with pytest.raises(ServiceError):
        service.source(uuid4(), "pptx")
    with pytest.raises(ServiceError):
        service.analysis(uuid4(), "pptx")
    assert timeouts == [120, 5]


def test_action_details_are_opt_in_and_evidence_png_opens(desktop_window, monkeypatch, qtbot):
    from dataclasses import replace
    from pathlib import Path

    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content)
    analysis = parse_analysis(payload, deck)
    slide = analysis.slides[0]
    first = slide.actions[0]
    second = replace(
        first,
        instance_id="second-action",
        validation_id=uuid4(),
        evidence=(replace(first.evidence[0], id=uuid4()),),
    )
    analysis = replace(analysis, slides=(replace(slide, actions=(first, second)),))
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: analysis)
    monkeypatch.setattr(
        ReviewService,
        "source",
        lambda *_args: DownloadedPowerPoint(content, str(deck), "revision-1"),
    )
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    review = window.review
    review.set_deck(deck, "Quarterly results.pptx", "review_ready", "pptx")
    window.navigation.setCurrentRow(2)
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert review.details_panel.isHidden()
    controls = review.action_table.cellWidget(0, 3)
    button = next(
        button for button in controls.findChildren(QPushButton) if button.text() == "Details"
    )
    qtbot.mouseClick(button, widgets.Qt.MouseButton.LeftButton)
    assert not review.details_panel.isHidden()
    assert "Validation record" in review.action_detail.toPlainText()
    second_controls = review.action_table.cellWidget(1, 3)
    second_details = next(
        button for button in second_controls.findChildren(QPushButton) if button.text() == "Details"
    )
    second_details.click()
    assert not review.details_panel.isHidden()
    assert review.evidence_choice.count() == 1
    assert review.evidence_choice.currentData() == second.evidence[0]
    png = (Path(__file__).parent / "fixtures/powerpoint/indexed-preview.png").read_bytes()
    requests = []

    def evidence(_self, validation_id, artifact_id, sha256, *, visual=False):
        assert visual
        requests.append((validation_id, artifact_id, sha256))
        return png, "image/png"

    monkeypatch.setattr(ReviewService, "evidence", evidence)
    review.open_evidence.click()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert review._evidence_dialog is not None and review._evidence_dialog.isVisible()
    assert requests == [(second.validation_id, second.evidence[0].id, second.evidence[0].sha256)]
    review.clear_private()
    assert review._evidence_dialog is None


def test_annotation_layout_uses_clear_space_and_refuses_crowded_slides():
    from buddy_desktop.powerpoint_contract import PowerPointError
    from buddy_desktop.powerpoint_layout import annotation_box
    from buddy_desktop.slide_contract import Region

    target = Region(50, 50, 300, 80)
    occupied = (target, Region(50, 180, 400, 160))
    box = annotation_box(target, 720, 540, "Revenue grew 12%", occupied)
    assert box.x >= 0 and box.y >= 0 and box.x + box.width <= 720 and box.y + box.height <= 540
    for obj in occupied:
        assert (
            box.x + box.width <= obj.x
            or obj.x + obj.width <= box.x
            or box.y + box.height <= obj.y
            or obj.y + obj.height <= box.y
        )
    with pytest.raises(PowerPointError, match="No clear space"):
        annotation_box(target, 720, 540, "A takeaway", (Region(0, 0, 720, 540),))


def test_busy_checks_refresh_without_reopening_or_downloading_the_source(
    desktop_window, monkeypatch, qtbot
):
    from dataclasses import replace

    content = b"PK-synthetic-source"
    deck, payload = powerpoint_payload(content, usable=False)
    payload["data"]["slides"][0]["actions"][0]["validation"]["reasons"] = [
        "powerpoint_worker_busy_use_dedicated_session"
    ]
    waiting = parse_analysis(payload, deck)
    current = [waiting]
    reads = []
    monkeypatch.setattr(ReviewService, "analysis", lambda *_args: current[0])

    def source_read(*_args):
        reads.append(1)
        return DownloadedPowerPoint(content, str(deck), "revision-1")

    monkeypatch.setattr(ReviewService, "source", source_read)
    window = desktop_window()
    window.account.session = FakeSession(
        tokens=Tokens("token", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    window.account.session_changed.emit()
    window.navigation.setCurrentRow(2)
    review = window.review
    review.set_deck(deck, "Waiting.pptx", "processing", "pptx")
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert review.action_table.item(0, 2).text() == "Waiting for PowerPoint"
    assert "automatically" in review.action_status.text()
    action = replace(waiting.slides[0].actions[0], state="validated", usable=True, reasons=())
    current[0] = replace(waiting, slides=(replace(waiting.slides[0], actions=(action,)),))
    # Review refreshes checks on its own while any are pending (no button).
    assert review.check_poll.isActive()
    review.check_poll.timeout.emit()
    qtbot.waitUntil(lambda: not review.runner.busy)
    assert review.action_table.item(0, 2).text() == "Ready"
    assert len(reads) == 1 and review.pdf_content == content
    assert "1 of 1 Ready" in review.check_label.text()
    assert not review.check_poll.isActive()


def test_countdown_follows_the_real_clock_even_when_ticks_are_late(qtbot, monkeypatch):
    """A busy window can deliver timer ticks late; the countdown must not stretch."""
    from PySide6.QtWidgets import QWidget

    import buddy_desktop.check_overlay as check_overlay
    from buddy_desktop.check_overlay import CheckOverlay

    clock = [100.0]
    monkeypatch.setattr(check_overlay.time, "monotonic", lambda: clock[0])
    host = QWidget()
    qtbot.addWidget(host)
    overlay = CheckOverlay(host)
    started = []
    overlay.start_requested.connect(lambda: started.append(True))
    overlay.announce(3, host)
    assert overlay.step.text() == "Starting in 10 seconds…"
    clock[0] += 4.2  # one late tick after 4.2 real seconds
    overlay._tick()
    assert overlay.step.text() == "Starting in 6 seconds…" and not started
    clock[0] += 5.9
    overlay._tick()
    assert started == [True]
