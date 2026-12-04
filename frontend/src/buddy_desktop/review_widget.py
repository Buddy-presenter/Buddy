"""Desktop review of persisted PDF analyses and their validation evidence."""

import hashlib
import json
import logging
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event
from uuid import UUID

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QImageReader,
    QPainter,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from buddy_desktop.account_widget import AccountWidget
from buddy_desktop.check_overlay import CheckOverlay
from buddy_desktop.config import AppConfig
from buddy_desktop.library_service import LibraryAccessExpired
from buddy_desktop.pdf_document import render
from buddy_desktop.powerpoint_review import PowerPointReviewSession
from buddy_desktop.powerpoint_session_binding import PowerPointSessionBinding
from buddy_desktop.preflight_service import PreflightService
from buddy_desktop.presentation_service import DownloadedPDF
from buddy_desktop.review_service import (
    ReviewAction,
    ReviewAnalysis,
    ReviewService,
)
from buddy_desktop.services import ServiceError
from buddy_desktop.tasks import TaskRunner
from buddy_desktop.views import Page, ProgressStrip, StatePanel, StatusLabel, group
from buddy_desktop.visuals import command
from buddy_identity.config import SessionExpired

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SavedSource:
    content: bytes
    revision: str
    sha256: str


# PowerPoint checks start automatically (after a countdown) where desktop PowerPoint exists.
AUTO_CHECKS = sys.platform == "win32"

# Rendered PDF pages kept for instant revisits; each is a 144-DPI ARGB image.
PAGE_CACHE_LIMIT = 8


@dataclass(frozen=True)
class LoadedReview:
    analysis: ReviewAnalysis | None
    pdf_content: bytes
    sizes: tuple[tuple[float, float], ...]
    first_image: QImage
    notice: str | None
    # The verified source, kept so reopening the same deck can skip the download.
    source: SavedSource | None = None


@dataclass(frozen=True)
class RenderedPage:
    index: int
    image: QImage


@dataclass(frozen=True)
class EvidenceResult:
    kind: str
    content: bytes
    mime: str


@dataclass(frozen=True)
class UpdatedChecks:
    analysis: ReviewAnalysis
    message: str | None = None


@dataclass(frozen=True)
class CorrectedAnalysis:
    analysis: ReviewAnalysis
    operation: str


@dataclass(frozen=True)
class ManualApprovalResult:
    analysis: ReviewAnalysis
    approved: bool


@dataclass(frozen=True)
class ActionNameResult:
    analysis: ReviewAnalysis


@dataclass(frozen=True)
class ReviewQABatch:
    counts: Counter[str]
    total: int
    reports: Path | None
    analysis: ReviewAnalysis | None = None


class ActionTable(QTableWidget):
    """Let the page scroll once; action rows never form a nested scroll area."""

    def fit_rows(self) -> None:
        self.resizeRowsToContents()
        for row in range(self.rowCount()):
            button = self.cellWidget(row, 3)
            minimum = button.sizeHint().height() + 16 if button else 64
            self.setRowHeight(row, max(minimum, self.rowHeight(row)))
        self.setFixedHeight(
            self.horizontalHeader().height()
            + sum(self.rowHeight(row) for row in range(self.rowCount()))
            + 2 * self.frameWidth()
            + 4
        )

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self.setColumnHidden(1, self.viewport().width() < 640)
        QTimer.singleShot(0, self.fit_rows)


def powerpoint_image(png: bytes) -> QImage:
    """Decode real Office indexed/RGB PNG exports with bounded image allocation."""
    if len(png) > 16 * 1024 * 1024 or not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ServiceError("PowerPoint returned an invalid slide preview.")
    buffer = QBuffer()
    buffer.setData(QByteArray(png))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if (
        not size.isValid()
        or max(size.width(), size.height()) > 2560
        or size.width() * size.height() > 4_194_304
    ):
        buffer.close()
        raise ServiceError("PowerPoint preview exceeds its image limit.")
    image = reader.read()
    buffer.close()
    if image.isNull() or image.size() != size:
        raise ServiceError("PowerPoint could not decode this slide preview.")
    return image


class PagePreview(QWidget):
    """Aspect-preserving read-only page image with a selected action region overlay."""

    def __init__(self) -> None:
        super().__init__()
        self._image = QImage()
        self._region: tuple[float, float, float, float] | None = None
        self._source_size: tuple[float, float] | None = None
        self.setMinimumSize(260, 200)
        self.setAccessibleName("Rendered PDF page")

    def set_page(
        self,
        image: QImage,
        region: tuple[float, float, float, float] | None,
        source_size: tuple[float, float] | None = None,
    ) -> None:
        self._image = image
        self._region = region
        self._source_size = source_size
        self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))
        if self._image.isNull():
            if self._source_size is None:
                return
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "Open the saved PowerPoint to see this slide.",
            )
            return
        target = self.rect().adjusted(8, 8, -8, -8)
        scale = min(target.width() / self._image.width(), target.height() / self._image.height())
        width, height = self._image.width() * scale, self._image.height() * scale
        left = target.x() + (target.width() - width) / 2
        top = target.y() + (target.height() - height) / 2
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        from PySide6.QtCore import QRectF

        painter.drawImage(QRectF(left, top, width, height), self._image)
        if self._region is not None:
            x, y, rw, rh = self._region
            if self._source_size is not None:
                sx, sy = (
                    self._image.width() / self._source_size[0],
                    self._image.height() / self._source_size[1],
                )
                x, y, rw, rh = x * sx, y * sy, rw * sx, rh * sy
            pen = QPen(QColor("#F5843D"), 2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(left + x * scale, top + y * scale, rw * scale, rh * scale))


def _action_status(action: ReviewAction, source_format: str) -> str:
    if action.manual_approved:
        return "Manually approved"
    if source_format == "pptx":
        if action.usable:
            return "Ready"
        if "powerpoint_worker_busy_use_dedicated_session" in action.reasons:
            return "Waiting for PowerPoint"
        if action.state in {"candidate", "validated"} and not action.semantic_verified:
            return "Needs check on this PC"
        return "Unavailable"
    if action.semantic_verified:
        return "visually verified"
    if action.state == "validated":
        return "execution validated; visual verification pending"
    return action.state.replace("-", " ")


class ReviewWidget(Page):
    """Saved review; PowerPoint actions run only after an explicit presenter command."""

    activity_changed = Signal(bool)
    signin_requested = Signal()
    back_requested = Signal()
    powerpoint_present_requested = Signal(object)
    powerpoint_invalidated = Signal()
    visual_qa_progress = Signal(int, int, int, object)
    # (generation, actions done, total, current attempt) while checking on this PC.
    check_step = Signal(int, int, int, int)
    # A manual approval changed which saved actions Present may use (analysis id).
    saved_actions_changed = Signal(str)
    # The reviewed PDF goes straight to Present (#288).
    pdf_present_requested = Signal(object)

    def __init__(self, config: AppConfig, account: AccountWidget) -> None:
        super().__init__("Review", "")
        self.config, self.account = config, account
        self.notice: QLabel
        self._refresh_after_run = False
        self.runner = TaskRunner(self)
        self.runner.succeeded.connect(self.completed)
        self.runner.failed.connect(self.failed)
        self.runner.idle.connect(self.idle)
        self.cleanup_runner = TaskRunner(self)
        self.cleanup_runner.idle.connect(self._cleanup_idle)
        self.cleanup_runner.failed.connect(
            lambda _id, message: self.notice.setText("Private PowerPoint cleanup: " + message)
        )
        self._cleanup_queue: list[PowerPointReviewSession] = []
        self._pptx_session: PowerPointReviewSession | None = None
        self._present_on_load = False
        self._evidence_dialog: QDialog | None = None
        self.source_format = "pdf"
        self.generation = 0
        self.request_generation = -1
        self.account_key: tuple[int, str | None, str] | None = None
        self.deck_id: UUID | None = None
        self.deck_title = ""
        self.deck_status = "uploaded"
        self.analysis: ReviewAnalysis | None = None
        self.pdf_content: bytes | None = None
        self.sizes: tuple[tuple[float, float], ...] = ()
        self.page_index = 0
        self.image = QImage()
        self.action_rows: tuple[ReviewAction, ...] = ()
        self.active = False
        self.closing = False
        self.account_busy = False
        self.pending_operation = ""
        self.pending_load = False
        # Account-bound, in-memory only: the last verified source for one deck and
        # rendered pages of the open PDF. Both are dropped when the account changes.
        self._source_cache: tuple[tuple[object, ...], SavedSource] | None = None
        self._loading_source_key: tuple[object, ...] | None = None
        self._page_cache: dict[int, QImage] = {}

        toolbar = QHBoxLayout()
        toolbar.setSpacing(14)
        self.back = QPushButton("Back to library")
        command(self.back, "chevron-left")
        self.back.setObjectName("quietButton")
        self.back.setAccessibleName("Return to presentation library")
        self.back.clicked.connect(self.back_requested.emit)
        toolbar.addWidget(self.back)
        self.heading = QLabel("Choose a presentation from your library to review.")
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setObjectName("deckTitle")
        self.heading.setWordWrap(True)
        toolbar.addWidget(self.heading, 1)
        self.body.addLayout(toolbar)

        self.state = StatePanel(centered=True)
        self.state.retry_requested.connect(self.load)
        self.body.addWidget(self.state)
        self.signin = QPushButton("Sign in")
        command(self.signin, "log-in", primary=True)
        self.signin.clicked.connect(self.signin_requested.emit)
        state_layout = self.state.layout()
        assert isinstance(state_layout, QVBoxLayout)
        state_layout.addWidget(self.signin, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.content = QWidget()
        self.content.setObjectName("reviewWorkspace")
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(20)
        self.notice = StatusLabel()
        self.notice.setText("")  # hidden until there is something to say
        self.notice.setObjectName("muted")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        content_layout.addWidget(self.notice)

        # Slide on the left with its own controls; what Buddy knows about it on the right.
        self.review_split = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.review_split.setSpacing(20)
        stage = QVBoxLayout()
        stage.setSpacing(12)
        self.side = QWidget()
        self.side.setObjectName("reviewSide")
        side_layout = QVBoxLayout(self.side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(10)
        self.review_split.addLayout(stage, 1)
        self.review_split.addWidget(self.side)
        content_layout.addLayout(self.review_split)
        self.slide_summary_title = QLabel("Slide summary")
        self.slide_summary_title.setObjectName("groupTitle")
        side_layout.addWidget(self.slide_summary_title)
        slide_card = QWidget()
        slide_card.setObjectName("group")
        slide_card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        slide_card_layout = QVBoxLayout(slide_card)
        slide_card_layout.setContentsMargins(18, 16, 18, 16)
        side_layout.addWidget(slide_card)
        side_layout.addSpacing(8)
        self.summary_layout = group("Presentation summary", side_layout)
        side_layout.addStretch(1)
        self.present_area = QWidget()
        present_layout = QVBoxLayout(self.present_area)
        present_layout.setContentsMargins(0, 0, 0, 0)
        present_layout.setSpacing(8)
        side_layout.addWidget(self.present_area)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary_layout.addWidget(self.summary)
        self._full_summary = ""
        self.summary_more = QPushButton("Read full summary")
        self.summary_more.setCheckable(True)
        self.summary_more.setObjectName("linkButton")
        self.summary_more.toggled.connect(self._expand_summary)
        self.summary_layout.addWidget(self.summary_more, alignment=Qt.AlignmentFlag.AlignLeft)
        self.summary_more.hide()

        navigation = QHBoxLayout()
        self.previous = QPushButton("Previous slide")
        command(self.previous, "chevron-left")
        self.previous.clicked.connect(lambda: self.show_page(self.page_index - 1))
        self.slide_counter = QLabel("No slides")
        self.slide_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.slide_counter.setAccessibleName("Slide position")
        self.next = QPushButton("Next slide")
        command(self.next, "chevron-right")
        self.next.clicked.connect(lambda: self.show_page(self.page_index + 1))
        navigation.addWidget(self.previous)
        navigation.addWidget(self.slide_counter, 1)
        navigation.addWidget(self.next)
        self.previous.setObjectName("quietButton")
        self.next.setObjectName("quietButton")
        self.slide_counter.setObjectName("slideCounter")
        powerpoint_row = QHBoxLayout()
        powerpoint_row.setSpacing(8)
        self.open_powerpoint = QPushButton("Open saved PowerPoint")
        command(self.open_powerpoint, "external-link")
        self.open_powerpoint.clicked.connect(self.open_saved_powerpoint)
        self.present_powerpoint = QPushButton("Present with Buddy")
        command(self.present_powerpoint, "presentation")
        self.present_powerpoint.clicked.connect(self.present_saved_powerpoint)
        self.present_powerpoint.setEnabled(False)
        self.reset_powerpoint_zoom = QPushButton("Reset zoom")
        command(self.reset_powerpoint_zoom, "refresh-cw")
        self.reset_powerpoint_zoom.clicked.connect(self.reset_saved_powerpoint_zoom)
        self.reset_powerpoint_zoom.hide()
        self.reset_powerpoint_zoom.setEnabled(False)
        self.run_powerpoint = QPushButton("Run action")
        self.run_powerpoint.setAccessibleName("Run selected action in PowerPoint")
        command(self.run_powerpoint, "arrow-right", primary=True)
        self.run_powerpoint.clicked.connect(self.run_selected_powerpoint_action)
        command(self.present_powerpoint, "presentation", primary=True)
        # A reviewed PDF is presented from here too, the last step of the path.
        self.present_pdf = QPushButton("Present")
        self.present_pdf.setAccessibleName("Present this PDF with Buddy")
        command(self.present_pdf, "presentation", primary=True)
        self.present_pdf.clicked.connect(self._present_pdf)
        for button in (
            self.open_powerpoint,
            self.present_powerpoint,
            self.run_powerpoint,
            self.present_pdf,
        ):
            button.hide()
        powerpoint_row.addWidget(self.open_powerpoint, 1)
        powerpoint_row.addWidget(self.reset_powerpoint_zoom)
        present_layout.addLayout(powerpoint_row)
        present_layout.addWidget(self.present_powerpoint)
        present_layout.addWidget(self.present_pdf)

        self.preview = PagePreview()
        self.preview.setMinimumHeight(300)
        self.stage_frame = QWidget()
        self.stage_frame.setObjectName("stageFrame")
        self.stage_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame_layout = QVBoxLayout(self.stage_frame)
        frame_layout.setContentsMargins(10, 10, 10, 10)
        frame_layout.addWidget(self.preview)
        stage.addWidget(self.stage_frame, 1)
        stage.addLayout(navigation)
        self.slide_summary = QLabel()
        self.slide_summary.setWordWrap(True)
        self.slide_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.slide_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        slide_card_layout.addWidget(self.slide_summary)

        content_layout.addSpacing(8)
        self.actions_title = QLabel("Suggested actions")
        self.actions_title.setObjectName("sectionTitle")
        self.actions_title.setWordWrap(True)
        action_header = QHBoxLayout()
        action_header.addWidget(self.actions_title, 1)
        # Checks run automatically and Review refreshes itself while they do, so the
        # manual refresh, run-all and correction controls are no longer shown.
        self.refresh_checks_button = QPushButton("Refresh checks")
        command(self.refresh_checks_button, "refresh-cw")
        self.refresh_checks_button.setEnabled(False)
        self.refresh_checks_button.setVisible(False)
        self.refresh_checks_button.clicked.connect(self.refresh_checks)
        action_header.addWidget(self.refresh_checks_button)
        self.visual_qa_button = QPushButton("Check again")
        command(self.visual_qa_button, "refresh-cw")
        self.visual_qa_button.setToolTip(
            "Run this action's automatic check again, for example after closing PowerPoint. "
            "Small target corrections are tried automatically."
        )
        self.visual_qa_button.setEnabled(False)
        self.visual_qa_button.setVisible(False)
        self.visual_qa_button.clicked.connect(self.run_selected_visual_qa)
        self.visual_qa_cancel = Event()
        self.visual_qa_progress.connect(self._show_visual_qa_progress)
        self.check_step.connect(self._show_check_step)
        action_header.addWidget(self.visual_qa_button)
        self.visual_qa_all_button = QPushButton("Check all again")
        command(self.visual_qa_all_button, "refresh-cw")
        self.visual_qa_all_button.setAccessibleName("Check every action again")
        self.visual_qa_all_button.setToolTip(
            "Run every action's check again, including actions that are already Ready. "
            "For PowerPoint, close other PowerPoint windows first and don't use the mouse "
            "or keyboard until it finishes."
        )
        self.visual_qa_all_button.setVisible(False)
        self.visual_qa_all_button.setEnabled(False)
        self.visual_qa_all_button.clicked.connect(self.recheck_all_visual_qa)
        action_header.addWidget(self.visual_qa_all_button)
        action_header.addWidget(self.run_powerpoint)
        content_layout.addLayout(action_header)
        self.visual_qa_correct = QCheckBox("Try bounded corrections")
        # Automatic checks always try bounded corrections; manual retries match them.
        self.visual_qa_correct.setChecked(True)
        self.visual_qa_correct.setVisible(False)
        self.visual_qa_correct.setToolTip(
            "If an action is rejected, try up to two source-bounded region corrections "
            "and recheck each in the real player. Saves every attempt."
        )
        content_layout.addWidget(self.visual_qa_correct)
        # Automatic check progress: a slim bar plus the same wording as Library.
        self.check_progress = QWidget()
        check_layout = QVBoxLayout(self.check_progress)
        check_layout.setContentsMargins(0, 0, 0, 0)
        check_layout.setSpacing(6)
        self.check_label = QLabel()
        self.check_label.setWordWrap(True)
        self.check_label.setTextFormat(Qt.TextFormat.PlainText)
        self.check_bar = ProgressStrip()
        check_layout.addWidget(self.check_label)
        check_layout.addWidget(self.check_bar)
        self.check_progress.hide()
        content_layout.addWidget(self.check_progress)
        # PowerPoint checks need this PC's desktop PowerPoint, so the owner starts them.
        self.desktop_banner = QFrame()
        self.desktop_banner.setObjectName("desktopCheckBanner")
        self.desktop_banner.setStyleSheet(
            "#desktopCheckBanner { background: #1F1107; border: 1px solid #6B3714;"
            " border-radius: 12px; }"
        )
        banner_layout = QHBoxLayout(self.desktop_banner)
        banner_layout.setContentsMargins(16, 12, 16, 12)
        self.desktop_banner_text = QLabel()
        self.desktop_banner_text.setWordWrap(True)
        self.desktop_check_button = QPushButton("Check on this PC")
        command(self.desktop_check_button, "play", primary=True)
        self.desktop_check_button.setAccessibleName("Check PowerPoint actions on this PC")
        self.desktop_check_button.clicked.connect(self.run_all_visual_qa)
        banner_layout.addWidget(self.desktop_banner_text, 1)
        banner_layout.addWidget(self.desktop_check_button)
        self.desktop_banner.hide()
        content_layout.addWidget(self.desktop_banner)
        self.check_overlay = CheckOverlay(self)
        # The run's cancel event is replaced per run; always stop the current one.
        self.check_overlay.stop_requested.connect(self._stop_checks)
        self.check_overlay.start_requested.connect(self.run_all_visual_qa)
        self.check_overlay.later_requested.connect(self._decline_auto_check)
        # PowerPoint checks start on their own after a visible countdown (Windows only,
        # where desktop PowerPoint exists). "Not now" skips a deck until Buddy restarts.
        self.auto_checks = AUTO_CHECKS
        self._auto_declined: set[UUID] = set()
        self.checks_available: bool | None = None
        self.check_poll = QTimer(self)
        self.check_poll.setInterval(5000)
        self.check_poll.timeout.connect(self.refresh_checks)
        self.visual_qa_status = QLabel()
        self.visual_qa_status.setWordWrap(True)
        self.visual_qa_status.setTextFormat(Qt.TextFormat.PlainText)
        self.visual_qa_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.visual_qa_status.setVisible(False)
        content_layout.addWidget(self.visual_qa_status)
        self.action_table = ActionTable(0, 4)
        self.action_table.setObjectName("reviewActions")
        self.action_table.setHorizontalHeaderLabels(["What it does", "Tool", "Availability", ""])
        self.action_table.setAccessibleName("Generated slide actions")
        self.action_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.action_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.action_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.action_table.horizontalHeader().setStretchLastSection(False)
        self.action_table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.action_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            self.action_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.action_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.action_table.setColumnWidth(3, 120)
        self.action_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.action_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.action_table.verticalHeader().hide()
        self.action_table.setWordWrap(True)
        self.action_table.setShowGrid(False)
        self.action_table.setMinimumHeight(130)
        self.action_table.itemSelectionChanged.connect(self.action_selected)
        content_layout.addWidget(self.action_table)
        self.action_status = QLabel("Select an action to inspect or run it.")
        self.action_status.setObjectName("muted")
        self.action_status.setWordWrap(True)
        self.action_status.setTextFormat(Qt.TextFormat.PlainText)
        content_layout.addWidget(self.action_status)
        # Region correction lives with the action's details, stacked so it fits narrow windows.
        self.correction_panel = QWidget()
        correction_column = QVBoxLayout(self.correction_panel)
        correction_column.setContentsMargins(0, 0, 0, 0)
        correction_column.setSpacing(8)
        correction_column.addWidget(QLabel("Focus region"))
        correction_layout = QHBoxLayout()
        correction_layout.setSpacing(8)
        correction_column.addLayout(correction_layout)
        correction_buttons = QHBoxLayout()
        correction_buttons.setSpacing(8)
        correction_column.addLayout(correction_buttons)
        self.region_inputs: list[QDoubleSpinBox] = []
        for name in ("X", "Y", "Width", "Height"):
            field = QDoubleSpinBox()
            field.setAccessibleName(f"Correct action region {name.lower()}")
            field.setDecimals(2)
            field.setRange(0, 100000)
            if name in {"Width", "Height"}:
                field.setMinimum(0.01)
            field.setSingleStep(1)
            field.setMinimumWidth(72)
            self.region_inputs.append(field)
            correction_layout.addWidget(field)
        self.save_correction = QPushButton("Save region")
        self.save_correction.clicked.connect(self.save_action_region)
        correction_buttons.addWidget(self.save_correction)
        self.disable_action = QPushButton("Disable action")
        self.disable_action.clicked.connect(self.disable_selected_action)
        correction_buttons.addWidget(self.disable_action)
        correction_buttons.addStretch(1)
        self.details_toggle = QPushButton("Action details & evidence")
        self.details_toggle.setCheckable(True)
        command(self.details_toggle, "chevron-right")
        content_layout.addWidget(self.details_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.details_toggle.hide()  # Each action row exposes its own Details control.
        self.details_panel = QWidget()
        self.details_panel.setObjectName("actionDetails")
        details_layout = QVBoxLayout(self.details_panel)
        details_layout.setContentsMargins(16, 16, 16, 16)
        details_layout.setSpacing(12)
        details_header = QHBoxLayout()
        details_header.addWidget(QLabel("Action details & execution proof"), 1)
        hide_details = QPushButton("Hide details")
        hide_details.clicked.connect(lambda: self.details_toggle.setChecked(False))
        details_header.addWidget(hide_details)
        details_layout.addLayout(details_header)
        self.details_panel.hide()
        self.details_toggle.toggled.connect(self.details_panel.setVisible)
        self.action_detail = QPlainTextEdit()
        self.action_detail.setReadOnly(True)
        self.action_detail.setAccessibleName("Selected action details and validation")
        self.action_detail.setMaximumHeight(170)
        details_layout.addWidget(self.action_detail)
        evidence_row = QHBoxLayout()
        evidence_row.addWidget(QLabel("Execution proof"))
        self.evidence_choice = QComboBox()
        self.evidence_choice.setAccessibleName("Available validation evidence")
        evidence_row.addWidget(self.evidence_choice, 1)
        self.open_evidence = QPushButton("View proof")
        command(self.open_evidence, "external-link")
        self.open_evidence.setToolTip(
            "View the real before/after slide images or execution report."
        )
        self.open_evidence.clicked.connect(self.load_evidence)
        evidence_row.addWidget(self.open_evidence)
        details_layout.addLayout(evidence_row)
        details_layout.addWidget(self.correction_panel)
        content_layout.addWidget(self.details_panel)
        self.body.addWidget(self.content, 1)
        self.content.hide()
        # Without a deck the toolbar and state sit together at the top, not spread apart.
        self.body.addStretch(1)
        self._arrange_split(self.width())

        account.session_changed.connect(self.account_changed)
        account.activity_changed.connect(self.account_activity)
        self.account_changed()

    def token(self) -> str | None:
        session = self.account.session
        if self.account_busy or session is None or session.cancelled.is_set() or not session.tokens:
            return None
        if time.monotonic() >= session.tokens.expires - 30:
            return None
        return session.tokens.access

    @staticmethod
    def _check_finished(action: ReviewAction) -> bool:
        """Checked by visual preflight: passed, rejected or needs review.

        A check waiting for desktop PowerPoint to close resumes on its own, so it
        still counts as in progress.
        """
        if action.usable:
            return True
        if "powerpoint_worker_busy_use_dedicated_session" in action.reasons:
            return False
        # Only a visual check finishes an action; execution results still need one.
        return action.semantic_verified or (
            action.validation_kind == "visual" and action.state in {"rejected", "needs-review"}
        )

    def _show_recheck(self, action: ReviewAction | None) -> None:
        # Only finished, failed checks can be retried; pending ones run on their own.
        failed = (
            action is not None
            and action.raw is not None
            and not action.usable
            and self._check_finished(action)
            and self.checks_available is not False
        )
        self.visual_qa_button.setVisible(failed)
        self.visual_qa_button.setEnabled(failed and not self.runner.busy and bool(self.token()))

    def _update_check_progress(self) -> None:
        actions = (
            [a for s in self.analysis.slides for a in s.actions if a.raw is not None]
            if self.analysis is not None
            else []
        )
        if not actions:
            self.check_progress.hide()
            self.check_poll.stop()
            self.visual_qa_all_button.hide()
            return
        total = len(actions)
        checked = sum(self._check_finished(a) for a in actions)
        ready = sum(a.usable for a in actions)
        desktop = self.source_format == "pptx"
        running = self.pending_operation == "visual_qa_all" and self.runner.busy
        # Once anything has been checked, the owner can always rerun every check.
        recheck = checked > 0 and self.checks_available is not False and not running
        self.visual_qa_all_button.setVisible(recheck)
        self.visual_qa_all_button.setEnabled(
            recheck and not self.runner.busy and bool(self.token())
        )
        self.desktop_banner.setVisible(
            desktop and checked < total and self.checks_available is not False and not running
        )
        if desktop and checked < total:
            remaining = total - checked
            minutes = max(1, round(remaining * 20 / 60))
            self.desktop_banner_text.setText(
                f"{remaining} PowerPoint action{'s' if remaining != 1 else ''} need a quick "
                "check on this PC before they can be used live (about "
                f"{minutes} min). PowerPoint opens full screen while Buddy takes screenshots, "
                "so don't use the mouse or keyboard until it finishes."
            )
        if self.checks_available is False:
            text = (
                "Action checks are off on this server, so suggested actions stay unavailable. "
                "You can still present every slide manually."
            )
            pending = False
        elif (
            desktop
            and checked < total
            and not running
            # Older analyses may still be waiting for PowerPoint; keep refreshing then.
            # New PowerPoint candidates simply await this PC's one-pass check.
            and not any(
                "powerpoint_worker_busy_use_dedicated_session" in a.reasons for a in actions
            )
        ):
            # Nothing changes until this PC runs the checks, so there is nothing to poll.
            text = (
                f"{checked} of {total} actions checked · {ready} Ready. "
                "The rest need a check on this PC."
            )
            self.check_label.setText(text)
            self.check_bar.set_progress(checked, total)
            self.check_bar.setVisible(True)
            self.check_progress.show()
            self.check_poll.stop()
            return
        elif checked < total:
            text = (
                f"Checking actions · {checked} of {total} checked · {ready} Ready. "
                "Each action is tried in the real player and checked visually; this page "
                "updates on its own."
            )
            pending = True
        else:
            text = f"All actions checked · {ready} of {total} Ready for live use."
            pending = False
        self.check_label.setText(text)
        self.check_bar.set_progress(checked, total)
        self.check_bar.setVisible(pending)
        self.check_progress.show()
        if pending and self.active:
            if not self.check_poll.isActive():
                self.check_poll.start()
        else:
            self.check_poll.stop()

    def _pending_desktop_actions(self) -> tuple[ReviewAction, ...]:
        if self.analysis is None or self.source_format != "pptx":
            return ()
        return tuple(
            action
            for slide in self.analysis.slides
            for action in slide.actions
            if action.raw is not None and not self._check_finished(action)
        )

    def maybe_auto_check(self) -> None:
        """Announce, then automatically start, this PC's PowerPoint checks."""
        pending = self._pending_desktop_actions()
        if (
            not self.auto_checks
            or not pending
            or not self.active
            or self.closing
            or self.runner.busy
            or self.deck_id is None
            or self.deck_id in self._auto_declined
            or self.checks_available is False
            or not self.check_overlay.isHidden()
            or not self.token()
        ):
            return
        # Announce at most once per deck per session; later runs are the user's choice.
        self._auto_declined.add(self.deck_id)
        self.check_overlay.announce(len(pending), self.window())

    def _stop_checks(self) -> None:
        logger.warning("desktop_check event=stop_pressed")
        self.visual_qa_cancel.set()

    def _decline_auto_check(self) -> None:
        if self.deck_id is not None:
            self._auto_declined.add(self.deck_id)
        self._update_check_progress()

    def run_selected_visual_qa(self) -> None:
        """Check again: rerun the selected action's check (after a failed check)."""
        row = self.action_table.currentRow()
        if 0 <= row < len(self.action_rows):
            self._run_checks((self.action_rows[row],))

    def run_all_visual_qa(self) -> None:
        """Check every PowerPoint action that has no finished check, on this PC."""
        if self.analysis is not None:
            pending = tuple(
                action
                for slide in self.analysis.slides
                for action in slide.actions
                if action.raw is not None and not self._check_finished(action)
            )
            self._run_checks(pending)

    def recheck_all_visual_qa(self) -> None:
        """Check all again: rerun every action's check, including finished ones."""
        if self.analysis is not None:
            self._run_checks(
                tuple(
                    action
                    for slide in self.analysis.slides
                    for action in slide.actions
                    if action.raw is not None
                )
            )

    def _show_visual_qa_progress(
        self, generation: int, completed: int, total: int, counts: dict[str, int]
    ) -> None:
        if generation != self.generation:
            return
        self.check_overlay.update_progress(completed, total, 0)
        self.visual_qa_status.setText(
            f"Checked {completed} of {total} · {counts.get('validated', 0)} Ready · "
            f"{counts.get('rejected', 0)} turned off · "
            f"{counts.get('unavailable', 0) + counts.get('failed', 0)} could not be checked"
        )

    def _show_check_step(self, generation: int, done: int, total: int, attempt: int) -> None:
        if generation == self.generation:
            self.check_overlay.update_progress(done, total, attempt)

    def _run_checks(self, actions: tuple[ReviewAction, ...]) -> None:
        analysis, content = self.analysis, self.pdf_content
        access = self.token()
        if (
            self.runner.busy
            or self.cleanup_runner.busy
            or self.closing
            or not access
            or analysis is None
            or content is None
            or not actions
        ):
            return
        screen = QGuiApplication.primaryScreen() or self.screen()
        scale = screen.devicePixelRatio()
        # Same display-scale rule as Present and both players.
        profile = "wide-2x" if scale == 2 else "wide-1x"
        size = screen.geometry().size()
        desktop = analysis.source_format == "pptx"
        viewport = (
            (round(size.width() * scale), round(size.height() * scale)) if desktop else (1280, 720)
        )
        qa_service = PreflightService(self.config, access)
        review_service = ReviewService(self.config, access)
        # Buddy's own Review preview must not hold PowerPoint during a check.
        preview, self._pptx_session = self._pptx_session, None
        generation = self.generation
        self.request_generation = generation
        self.pending_operation = "visual_qa_all"
        cancelled = self.visual_qa_cancel = Event()
        self.visual_qa_button.setEnabled(False)
        self.visual_qa_all_button.hide()
        self.run_powerpoint.setEnabled(False)
        self.desktop_banner.hide()
        total = len(actions)
        if desktop:
            self.check_overlay.start(total, self.window())
        self.visual_qa_status.setText(f"Checking {total} action{'s' if total != 1 else ''}…")
        self.activity_changed.emit(True)

        session = self.account.session

        def fresh_access() -> str:
            # Access tokens last minutes and a full PowerPoint run lasts longer. Always
            # use the session's current token (refreshing it when close to expiry),
            # never a copy taken when the run started.
            nonlocal qa_service, review_service
            if session is None:
                return qa_service.access
            try:
                access = session.fresh_access(margin=90)
            except SessionExpired:
                raise LibraryAccessExpired("Sign in again to check actions.") from None
            if access != qa_service.access:
                qa_service = PreflightService(self.config, access)
                review_service = ReviewService(self.config, access)
            return access

        def work() -> ReviewQABatch:
            if preview is not None:
                preview.close()
            counts: Counter[str] = Counter()
            for index, action in enumerate(actions):
                if cancelled.is_set():
                    logger.warning("desktop_check event=run_cancelled at=%d of=%d", index, total)
                    break
                try:
                    fresh_access()
                    if desktop:
                        report = qa_service.run_on_desktop(
                            analysis.id,
                            action.instance_id,
                            content,
                            profile=profile,
                            viewport=viewport,
                            cancelled=cancelled,
                            progress=partial(self.check_step.emit, generation, index, total),
                        )
                    else:
                        report = qa_service.run(
                            analysis.id,
                            action.instance_id,
                            profile=profile,
                            viewport=viewport,
                            correct=True,
                            cancelled=cancelled,
                        )
                    counts[report["state"]] += 1
                except LibraryAccessExpired:
                    raise
                except ServiceError as exc:
                    # Fixed, content-free messages; they say which step failed.
                    logger.warning("desktop_check event=service_error message=%s", exc)
                    counts["failed"] += 1
                self.visual_qa_progress.emit(generation, index + 1, total, dict(counts))
            fresh_access()
            return ReviewQABatch(
                counts,
                total,
                None,
                review_service.analysis(analysis.deck_id, analysis.source_format),
            )

        self.runner.submit(work)

    def refresh_checks(self) -> None:
        access = self.token()
        if (
            self.runner.busy
            or self.closing
            or self.analysis is None
            or not access
            or self.deck_id is None
        ):
            return
        service = ReviewService(self.config, access)
        deck_id, source_format = self.deck_id, self.source_format
        self.request_generation = self.generation
        self.pending_operation = "checks"
        self.refresh_checks_button.setEnabled(False)
        self.activity_changed.emit(True)

        def work() -> UpdatedChecks | LibraryAccessExpired:
            try:
                return UpdatedChecks(service.analysis(deck_id, source_format))
            except LibraryAccessExpired as exc:
                return exc

        self.runner.submit(work)

    def _submit_correction(
        self,
        *,
        region: tuple[float, float, float, float] | None = None,
        disable: bool = False,
    ) -> None:
        row = self.action_table.currentRow()
        if self.runner.busy or not 0 <= row < len(self.action_rows) or self.analysis is None:
            return
        action, analysis, access = self.action_rows[row], self.analysis, self.token()
        if not access:
            return
        service = ReviewService(self.config, access)
        self.request_generation = self.generation
        self.pending_operation = "correction"
        self.save_correction.setEnabled(False)
        self.disable_action.setEnabled(False)
        self.notice.setText("Saving a new analysis revision…")
        self.activity_changed.emit(True)

        def work() -> CorrectedAnalysis | LibraryAccessExpired:
            try:
                updated = service.correct_action(
                    analysis,
                    action,
                    region=region,
                    disable=disable,
                )
                return CorrectedAnalysis(updated, "disable" if disable else "set_region")
            except LibraryAccessExpired as exc:
                return exc

        self.runner.submit(work)

    def _set_manual_approval(self, action: ReviewAction, *, approve: bool) -> None:
        if self.runner.busy or self.analysis is None:
            return
        access = self.token()
        if not access:
            return
        analysis = self.analysis
        service = ReviewService(self.config, access)
        self.request_generation = self.generation
        self.pending_operation = "manual_approval"
        self.notice.setText(
            "Approving this action for presentations…" if approve else "Removing manual approval…"
        )
        self.activity_changed.emit(True)

        def work() -> ManualApprovalResult | LibraryAccessExpired:
            try:
                updated = service.set_manual_approval(analysis, action, approve=approve)
                return ManualApprovalResult(updated, approve)
            except LibraryAccessExpired as exc:
                return exc

        self.runner.submit(work)

    def toggle_manual_approval(self, row: int) -> None:
        if not 0 <= row < len(self.action_rows):
            return
        action = self.action_rows[row]
        self._set_manual_approval(action, approve=not action.manual_approved)

    def edit_action_name(self, row: int) -> None:
        if self.runner.busy or self.analysis is None or not 0 <= row < len(self.action_rows):
            return
        action = self.action_rows[row]
        current = action.voice_name or action.purpose
        name, accepted = QInputDialog.getText(
            self, "Edit action name", "Name Buddy should recognize:", text=current
        )
        name = " ".join(name.split())
        if not accepted or not name or name == current:
            return
        if len(name) > 128:
            self.notice.setText("Action names must be 128 characters or fewer.")
            return
        access = self.token()
        if not access:
            return
        analysis = self.analysis
        service = ReviewService(self.config, access)
        self.request_generation = self.generation
        self.pending_operation = "action_name"
        self.notice.setText("Saving the name Buddy will recognize…")
        self.activity_changed.emit(True)

        def work() -> ActionNameResult | LibraryAccessExpired:
            try:
                return ActionNameResult(service.set_action_name(analysis, action, name=name))
            except LibraryAccessExpired as exc:
                return exc

        self.runner.submit(work)

    def save_action_region(self) -> None:
        if not 0 <= self.action_table.currentRow() < len(self.action_rows):
            return
        self._submit_correction(
            region=(
                self.region_inputs[0].value(),
                self.region_inputs[1].value(),
                self.region_inputs[2].value(),
                self.region_inputs[3].value(),
            )
        )

    def disable_selected_action(self) -> None:
        self._submit_correction(disable=True)

    def configure(self, config: AppConfig) -> None:
        self.config = config
        self.clear_private()
        self.account_changed()

    def set_deck(
        self,
        deck_id: UUID,
        title: str,
        status: str = "uploaded",
        source_format: str = "pdf",
        *,
        present: bool = False,
    ) -> None:
        if source_format not in {"pdf", "pptx"}:
            raise ServiceError("Unsupported presentation source format.")
        self.source_format = source_format
        self.deck_id, self.deck_title, self.deck_status = deck_id, title, status
        self.clear_private(keep_deck=True)
        self._present_on_load = present
        self.pending_load = True
        if self.active:
            self.load()

    def activate(self, active: bool) -> None:
        self.active = active
        if not active:
            self._present_on_load = False
            self.check_poll.stop()
        elif self.analysis is not None:
            self._update_check_progress()
        if active and self.deck_id is not None and self.token() and self.pdf_content is None:
            if self.runner.busy:
                if self.request_generation != self.generation:
                    self.pending_load = True
            else:
                self.load()

    def account_activity(self, busy: bool) -> None:
        if (
            busy
            and self.account.operation in {"check", "profile"}
            and self.account.session
            and self.account.session.tokens
        ):
            # Routine checks do not change identity. Preserve cached private review
            # data while a near-expiry token refresh is being verified.
            return
        self.account_busy = busy
        if busy and self.account.operation not in {"check", "profile"}:
            # Session checks and profile reads do not change the signed-in identity.
            # Keep the current review visible; only identity-changing operations
            # clear private review data.
            self.clear_private()
            self.state.show_state("Checking account", "Private review data is being cleared.")

    def account_changed(self) -> None:
        session = self.account.session
        tokens = session.tokens if session else None
        key = (
            (id(session), self.account.account_id, self.config.api_url)
            if tokens is not None and time.monotonic() < tokens.expires
            else None
        )
        if key != self.account_key:
            self.clear_private(keep_deck=False)
            self.deck_id = None
            self.deck_title = ""
        self.account_key = key
        if key is None:
            self.state.show_state(
                "Sign in to review", "Saved presentations are private to your account."
            )
            self.signin.show()
        elif self.deck_id is None:
            self.state.show_state(
                "Choose a presentation", "Open Review from a PDF in your library."
            )
            self.signin.hide()
        else:
            self.signin.hide()
            if self.token() and self.active and self.pdf_content is None:
                self.load()

    def clear_private(self, *, keep_deck: bool = False) -> None:
        if self.pending_operation == "visual_qa_all" and self.runner.busy:
            import traceback

            caller = " < ".join(
                frame.name for frame in reversed(traceback.extract_stack(limit=6)[:-1])
            )
            logger.warning("desktop_check event=run_cancelled_by_clear caller=%s", caller)
        self._present_on_load = False
        self.powerpoint_invalidated.emit()
        self._close_evidence()
        self.details_toggle.setChecked(False)
        if self._pptx_session is not None:
            self._pptx_session.cancelled.set()
            self._cleanup_queue.append(self._pptx_session)
            self._pptx_session = None
            self._cleanup_idle()
        self.generation += 1
        self.analysis = None
        self.pdf_content = None
        self._page_cache.clear()
        self.sizes = ()
        self.page_index = 0
        self.image = QImage()
        self.action_rows = ()
        self.action_table.setRowCount(0)
        self.action_detail.clear()
        self.evidence_choice.clear()
        self.preview.set_page(QImage(), None)
        self.notice.clear()
        self.summary.clear()
        self._full_summary = ""
        self.summary_more.setChecked(False)
        self.summary_more.hide()
        self.slide_summary.clear()
        self.content.hide()
        self.run_powerpoint.setEnabled(False)
        self.reset_powerpoint_zoom.setEnabled(False)
        self.open_powerpoint.setEnabled(False)
        self.present_powerpoint.setEnabled(False)
        self.refresh_checks_button.setEnabled(False)
        self.visual_qa_button.setEnabled(False)
        self.visual_qa_cancel.set()
        self.visual_qa_all_button.setEnabled(False)
        self.visual_qa_all_button.hide()
        self.visual_qa_status.clear()
        self.visual_qa_button.setVisible(False)
        self.check_poll.stop()
        self.check_progress.hide()
        self.pending_load = False
        if not keep_deck:
            # Identity, backend or sign-out changes must not reuse private sources.
            self._source_cache = None
            self.deck_id = None
            self.deck_title = ""

    def load(self) -> None:
        deck_id, deck_status, access = self.deck_id, self.deck_status, self.token()
        source_format = self.source_format
        if deck_id is None or not access or self.closing:
            return
        if self.runner.busy:
            self.pending_load = True
            return
        self.pending_load = False
        self.generation += 1
        self.request_generation = self.generation
        self.pending_operation = "load"
        self.state.show_state(
            "Loading saved review", "Checking saved analysis and its private presentation source."
        )
        self.signin.hide()
        service = ReviewService(self.config, access)
        source_key = (self.account_key, self.config.api_url, deck_id, source_format)
        self._loading_source_key = source_key
        cached = (
            self._source_cache[1]
            if self._source_cache is not None and self._source_cache[0] == source_key
            else None
        )

        def download() -> SavedSource:
            downloaded = (
                service.source(deck_id, "pptx")
                if source_format == "pptx"
                else service.source(deck_id)
            )
            return SavedSource(
                downloaded.content,
                downloaded.revision,
                hashlib.sha256(downloaded.content).hexdigest(),
            )

        def work() -> LoadedReview | LibraryAccessExpired:
            analysis: ReviewAnalysis | None = None
            notice = None
            # A first PDF open downloads the source while the analysis is read.
            # PowerPoint sources stay deferred until a saved analysis exists, and a
            # cached source is reused only if it matches the current analysis.
            pool = (
                ThreadPoolExecutor(max_workers=1)
                if cached is None and source_format == "pdf"
                else None
            )
            early = pool.submit(download) if pool is not None else None
            try:
                analysis = (
                    service.analysis(deck_id, "pptx")
                    if source_format == "pptx"
                    else service.analysis(deck_id)
                )
            except LibraryAccessExpired as exc:
                if pool is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
                return exc
            except ServiceError as exc:
                notice = str(exc)
                if analysis is None:
                    notice += " " + {
                        "uploaded": "Library status: awaiting processing.",
                        "queued": "Library status: processing is queued.",
                        "processing": "Library status: processing is still running.",
                        "failed": "Library status: processing failed.",
                        "incomplete": (
                            "Library status: processing finished with unavailable assets."
                        ),
                        "ready": "Library status: processing is complete.",
                    }.get(deck_status, "")
            if source_format == "pptx" and analysis is None:
                # A PowerPoint preview needs its saved native slide manifest. Do
                # not download a large source while analysis is still pending.
                return LoadedReview(None, b"", (), QImage(), notice)
            try:
                if early is not None:
                    source = early.result()
                elif (
                    cached is not None
                    and analysis is not None
                    and cached.revision == analysis.source_revision
                    and cached.sha256 == analysis.source_sha256
                ):
                    source = cached
                else:
                    source = download()
            except LibraryAccessExpired as exc:
                return exc
            finally:
                if pool is not None:
                    pool.shutdown(wait=False)
            content_hash = source.sha256
            if analysis is not None and (
                analysis.source_revision != source.revision
                or analysis.source_sha256 != content_hash
                or analysis.source_format != source_format
            ):
                analysis = None
                notice = (
                    "The saved analysis belongs to a different source revision. "
                    "Action details are hidden; reload after processing the current source."
                )
            if source_format == "pptx":
                return LoadedReview(
                    analysis,
                    source.content,
                    tuple((slide.width, slide.height) for slide in analysis.slides)
                    if analysis
                    else (),
                    QImage(),
                    notice
                    or (
                        "PowerPoint summaries use extracted text and notes; unreadable visuals "
                        "are identified explicitly. Open the saved source to inspect its slides."
                    ),
                    source,
                )
            metadata, first = render(source.content, 0)
            sizes = tuple(tuple(size) for size in metadata["sizes"])
            if (
                analysis is not None
                and tuple((slide.width, slide.height) for slide in analysis.slides) != sizes
            ):
                analysis = None
                notice = (
                    "PDF page geometry differs from the saved analysis. The PDF is available "
                    "to browse without action overlays."
                )
            if analysis is not None and len(analysis.slides) != len(sizes):
                analysis = None
                notice = (
                    "PDF page count differs from the saved analysis. The PDF is available to "
                    "browse without action overlays."
                )
            return LoadedReview(analysis, source.content, sizes, first, notice, source)

        self.activity_changed.emit(True)
        self.runner.submit(work)

    def completed(self, identifier: int, result: object) -> None:
        if self.closing or self.request_generation != self.generation or not self.active:
            if isinstance(result, ReviewQABatch):
                logger.warning(
                    "desktop_check event=run_result_dropped closing=%s stale=%s active=%s",
                    self.closing,
                    self.request_generation != self.generation,
                    self.active,
                )
            return
        if isinstance(result, ReviewQABatch):
            ready = (
                sum(a.usable for s in result.analysis.slides for a in s.actions)
                if result.analysis is not None
                else -1
            )
            logger.info(
                "desktop_check event=run_finished checked=%d total=%d validated=%d ready_after=%d",
                sum(result.counts.values()),
                result.total,
                result.counts["validated"],
                ready,
            )
        if identifier < 1:
            return
        operation, self.pending_operation = self.pending_operation, ""
        if isinstance(result, LibraryAccessExpired):
            self.account.verify_resource_access(str(result))
            self.state.show_state(
                "Review unavailable", "Could not verify access to this presentation.", retry=True
            )
            self.content.hide()
        elif isinstance(result, ReviewQABatch):
            self.check_overlay.hide()
            if result.analysis is not None:
                self.analysis = result.analysis
                self._display_page()
            counts = result.counts
            completed = sum(counts.values())
            unchecked = counts["unavailable"] + counts["failed"]
            self.visual_qa_status.setText(
                f"Checked {completed} of {result.total}: {counts['validated']} Ready, "
                f"{counts['rejected']} turned off"
                + (
                    f", {unchecked} could not be checked (open Details to see why)"
                    if unchecked
                    else ""
                )
                + ". Screenshots are saved with each action."
            )
        elif isinstance(result, UpdatedChecks):
            current = self.analysis
            if current is None or (
                result.analysis.id,
                result.analysis.source_revision,
                result.analysis.source_sha256,
            ) != (current.id, current.source_revision, current.source_sha256):
                self.notice.setText(
                    "The saved analysis changed. Open this deck again from Library."
                )
                return
            self.analysis = result.analysis
            # Progress is shown by the check bar; automatic refreshes stay quiet.
            self._display_page()
        elif isinstance(result, CorrectedAnalysis):
            self.analysis = result.analysis
            self._display_page()
            if result.operation == "disable":
                self.notice.setText(
                    f"Action disabled in analysis version {result.analysis.version}. "
                    "Existing presentation sessions keep their original actions."
                )
            else:
                self.notice.setText(
                    f"Region saved in analysis version {result.analysis.version}. "
                    "The corrected action remains gated until validation; existing sessions "
                    "are unchanged."
                )
        elif isinstance(result, ManualApprovalResult):
            self.analysis = result.analysis
            self._display_page()
            self.saved_actions_changed.emit(str(result.analysis.id))
            self.notice.setText(
                "Action manually approved and available in Present."
                if result.approved
                else "Manual approval removed; automatic validation status is unchanged."
            )
        elif isinstance(result, ActionNameResult):
            self.analysis = result.analysis
            self._display_page()
            self.saved_actions_changed.emit(str(result.analysis.id))
            self.notice.setText("Action name saved. Buddy will recognize this name in Present.")
        elif isinstance(result, LoadedReview):
            self.analysis = result.analysis
            self.pdf_content = result.pdf_content
            # This account-bound PDF is cleared when the account or backend changes.
            if result.source is not None and self._loading_source_key is not None:
                self._source_cache = (self._loading_source_key, result.source)
            self._page_cache.clear()
            if self.source_format == "pdf" and not result.first_image.isNull():
                self._page_cache[0] = result.first_image
            notices = [result.notice] if result.notice else []
            if result.analysis is not None and result.analysis.action_limit_reached:
                if self.source_format == "pptx":
                    notices.append(
                        "The action capacity was reached; some possible targets may be missing."
                    )
                else:
                    notices.append(
                        "The PDF action inventory reached a processing limit; some targets may be "
                        "missing. Review every slide before presenting."
                    )
            self.notice.setText("\n\n".join(notices))
            self.sizes = result.sizes
            self.image = result.first_image
            self.page_index = 0
            self.heading.setText(self.deck_title)
            self.summary.setText(
                self._summary_text(
                    result.analysis.presentation_summary if result.analysis else None,
                    result.analysis.publication if result.analysis else "unavailable",
                )
            )
            self.content.show()
            self._full_summary = self.summary.text()
            self.summary_more.setChecked(False)
            self.summary_more.setVisible(len(self._full_summary) > 600)
            self._expand_summary(False)
            powerpoint = self.source_format == "pptx"
            self.open_powerpoint.setVisible(powerpoint)
            self.present_powerpoint.setVisible(powerpoint)
            self.present_pdf.setVisible(
                not powerpoint
                and self.pdf_content is not None
                and self.analysis is not None
                and self.analysis.source_revision is not None
            )
            self.reset_powerpoint_zoom.setVisible(powerpoint)
            self.run_powerpoint.setVisible(powerpoint)
            self.open_powerpoint.setEnabled(
                powerpoint
                and sys.platform == "win32"
                and self.analysis is not None
                and self.analysis.office_safe
            )
            self.open_powerpoint.setToolTip(
                "Desktop PowerPoint on Windows is required."
                if sys.platform != "win32"
                else "Sources with external links or embedded active material cannot be opened."
                if self.analysis is not None and not self.analysis.office_safe
                else "Open the verified source read-only in desktop PowerPoint."
            )
            self.state.hide()
            self._display_page()
        elif isinstance(result, EvidenceResult):
            self._show_evidence(result)
        elif isinstance(result, RenderedPage):
            self.page_index, self.image = result.index, result.image
            if self.source_format == "pdf" and not result.image.isNull():
                self._remember_page(result.index, result.image)
            self._display_page()
            self.present_powerpoint.setEnabled(
                self.source_format == "pptx"
                and self._pptx_session is not None
                and getattr(self._pptx_session, "binding", None) is not None
                and self.analysis is not None
                and self.analysis.publication in {"published", "partial", "awaiting_validation"}
            )
            if operation == "powerpoint_action":
                self.notice.setText(
                    "PowerPoint action completed on the saved source. Execution validation "
                    "does not establish semantic correctness."
                )

    def _present_pdf(self) -> None:
        analysis, content = self.analysis, self.pdf_content
        if content is None or analysis is None or analysis.source_revision is None:
            return
        if self.deck_id is None:
            return
        self.pdf_present_requested.emit(
            DownloadedPDF(content, str(self.deck_id), analysis.source_revision)
        )

    def _arrange_split(self, width: int) -> None:
        """Side column beside the slide on wide windows, under it on narrow ones."""
        if width >= 900:
            self.review_split.setDirection(QBoxLayout.Direction.LeftToRight)
            self.side.setFixedWidth(340)
        else:
            self.review_split.setDirection(QBoxLayout.Direction.TopToBottom)
            self.side.setMinimumWidth(0)
            self.side.setMaximumWidth(16777215)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._arrange_split(event.size().width())
        super().resizeEvent(event)

    @staticmethod
    def _summary_text(summary: object, publication: str) -> str:
        if summary is None:
            return (
                f"Analysis status: {publication.replace('_', ' ')}. "
                "No matching saved analysis is available yet."
            )
        status = getattr(summary, "status", "unavailable")
        if status == "available":
            return getattr(summary, "text", None) or "Summary text is unavailable."
        if status == "pending":
            return "The presentation summary is still being prepared."
        return "Presentation summary unavailable: " + str(
            getattr(summary, "reason", None) or "No reason was saved."
        )

    def _expand_summary(self, expanded: bool) -> None:
        text = self._full_summary
        if not expanded and len(text) > 600:
            text = text[:600].rsplit(" ", 1)[0] + "…"
        self.summary.setText(text)
        self.summary_more.setText("Show less" if expanded else "Read full summary")

    def failed(self, identifier: int, message: str) -> None:
        if self.closing or identifier < 1 or self.request_generation != self.generation:
            return
        operation, self.pending_operation = self.pending_operation, ""
        self._present_on_load = False
        if operation == "evidence":
            self.notice.setText("Validation evidence unavailable: " + message)
            self.open_evidence.setEnabled(self.evidence_choice.count() > 0)
            return
        if operation in {"visual_qa", "visual_qa_all"}:
            logger.warning("desktop_check event=run_failed message=%s", message[:120])
            # Checks that finished before the failure are saved: show them.
            self._refresh_after_run = True
            self.check_overlay.hide()
            self.visual_qa_status.setText("Action checks stopped: " + message)
            self._update_check_progress()
            return
        if operation == "checks":
            self.notice.setText("Could not refresh checks: " + message)
            return
        if operation == "correction":
            self.notice.setText("Could not save the correction: " + message)
            self.save_correction.setEnabled(True)
            self.disable_action.setEnabled(True)
            return
        if operation == "manual_approval":
            self.notice.setText("Could not change action approval: " + message)
            return
        if operation == "action_name":
            self.notice.setText("Could not save the action name: " + message)
            return
        if operation == "page":
            self.notice.setText("Page could not be rendered: " + message)
            return
        if operation in {"powerpoint_open", "powerpoint_action"}:
            self.notice.setText("PowerPoint: " + message)
            return
        self.state.show_state("Review unavailable", message, retry=True)
        self.content.hide()

    def idle(self) -> None:
        self.reset_powerpoint_zoom.setEnabled(
            self.source_format == "pptx"
            and self._pptx_session is not None
            and not self.runner.busy
            and not self.closing
            and bool(self.token())
        )
        row = self.action_table.currentRow()
        can_correct = (
            self.analysis is not None
            and self.token() is not None
            and 0 <= row < len(self.action_rows)
            and self.action_rows[row].raw is not None
        )
        self.save_correction.setEnabled(can_correct)
        self.disable_action.setEnabled(can_correct)
        if self._refresh_after_run and not self.runner.busy:
            self._refresh_after_run = False
            if self.analysis is not None and self.token():
                self.refresh_checks()
                return
        if (
            self.pending_load
            and self.active
            and self.deck_id is not None
            and self.token()
            and not self.closing
        ):
            self.load()
            return
        row = self.action_table.currentRow()
        self._show_recheck(self.action_rows[row] if 0 <= row < len(self.action_rows) else None)
        # Loading or a run finished: Check all again may now be usable.
        self._update_check_progress()
        if self.source_format == "pptx" and self.action_rows:
            self.action_selected()
        if not self._present_on_load:
            # Never interrupt "present this deck" with an automatic check.
            self.maybe_auto_check()
        if self._present_on_load and self.active and not self.runner.busy:
            if self.present_powerpoint.isEnabled():
                self._present_on_load = False
                self.present_saved_powerpoint()
            elif (
                self.open_powerpoint.isEnabled()
                and self._pptx_session is None
                and self.analysis is not None
                and self.analysis.publication in {"published", "partial", "awaiting_validation"}
                and self.pdf_content
                and self.token()
            ):
                self.open_saved_powerpoint()
                return
            else:
                self._present_on_load = False
                self.notice.setText(
                    "Present requires a published analysis and a saved source "
                    "that PowerPoint can open."
                )
        self.activity_changed.emit(self.cleanup_runner.busy)

    def _cleanup_idle(self) -> None:
        if self.cleanup_runner.busy:
            return
        if self._cleanup_queue:
            session = self._cleanup_queue.pop(0)
            self.activity_changed.emit(True)
            self.cleanup_runner.submit(session.close)
        else:
            self.activity_changed.emit(self.runner.busy)

    def open_saved_powerpoint(self) -> None:
        analysis, content = self.analysis, self.pdf_content
        if (
            self.runner.busy
            or self.closing
            or self.source_format != "pptx"
            or analysis is None
            or not analysis.office_safe
            or content is None
            or not self.token()
        ):
            return
        if self._pptx_session is None or self._pptx_session.cancelled.is_set():
            self._pptx_session = PowerPointReviewSession()
        session, index = self._pptx_session, self.page_index
        self.request_generation, self.pending_operation = self.generation, "powerpoint_open"
        self.activity_changed.emit(True)
        self.runner.submit(
            lambda: RenderedPage(
                index, powerpoint_image(session.open(content, analysis, index).png)
            )
        )

    def present_saved_powerpoint(self) -> None:
        session = self._pptx_session
        binding = getattr(session, "binding", None)
        if (
            self.runner.busy
            or self.closing
            or not self.token()
            or not isinstance(binding, PowerPointSessionBinding)
            or self.analysis is None
            or self.analysis.publication not in {"published", "partial", "awaiting_validation"}
            or binding.analysis_id != str(self.analysis.id)
            or binding.deck_id != str(self.deck_id)
            or binding.source_revision != self.analysis.source_revision
            or binding.source_sha256 != self.analysis.source_sha256
        ):
            return
        self.powerpoint_present_requested.emit(binding)

    def run_selected_powerpoint_action(self) -> None:
        row = self.action_table.currentRow()
        analysis, session = self.analysis, self._pptx_session
        if (
            self.runner.busy
            or self.closing
            or not self.token()
            or session is None
            or analysis is None
            or self.source_format != "pptx"
            or not 0 <= row < len(self.action_rows)
        ):
            return
        action, index = self.action_rows[row], self.page_index
        if not action.usable:
            return
        self.request_generation, self.pending_operation = self.generation, "powerpoint_action"
        self.activity_changed.emit(True)
        self.runner.submit(
            lambda: RenderedPage(
                index, powerpoint_image(session.apply(action, analysis, index).png)
            )
        )

    def reset_saved_powerpoint_zoom(self) -> None:
        session, analysis, index = self._pptx_session, self.analysis, self.page_index
        if (
            session is None
            or analysis is None
            or self.runner.busy
            or self.closing
            or self.source_format != "pptx"
            or not self.token()
        ):
            return
        self.request_generation, self.pending_operation = self.generation, "powerpoint_action"
        self.activity_changed.emit(True)
        self.runner.submit(
            lambda: RenderedPage(
                index, powerpoint_image(session.reset_zoom(index, analysis.slides[index]).png)
            )
        )

    def show_page(self, index: int) -> None:
        if self.runner.busy or self.pdf_content is None or not 0 <= index < len(self.sizes):
            return
        if index == self.page_index:
            return
        if self.source_format == "pptx":
            session, analysis = self._pptx_session, self.analysis
            if session is None or analysis is None:
                self.page_index, self.image = index, QImage()
                self._display_page()
            else:
                self.request_generation, self.pending_operation = self.generation, "page"
                self.runner.submit(
                    lambda: RenderedPage(
                        index,
                        powerpoint_image(session.show(index, analysis.slides[index]).png),
                    )
                )
            return
        cached = self._page_cache.get(index)
        if cached is not None:
            # Revisiting a page needs no new isolated renderer process.
            self._remember_page(index, cached)
            self.page_index, self.image = index, cached
            self._display_page()
            return
        self.request_generation = self.generation
        self.pending_operation = "page"
        content = self.pdf_content
        self.activity_changed.emit(True)
        self.runner.submit(lambda: RenderedPage(index, render(content, index)[1]))

    def _remember_page(self, index: int, image: QImage) -> None:
        self._page_cache.pop(index, None)
        self._page_cache[index] = image
        while len(self._page_cache) > PAGE_CACHE_LIMIT:
            self._page_cache.pop(next(iter(self._page_cache)))

    def _display_page(self) -> None:
        if not self.sizes or not 0 <= self.page_index < len(self.sizes):
            return
        slide = self.analysis.slides[self.page_index] if self.analysis else None
        previous_row = self.action_table.currentRow()
        selected_action = (
            self.action_rows[previous_row].instance_id
            if 0 <= previous_row < len(self.action_rows)
            else None
        )
        self.slide_counter.setText(f"Slide {self.page_index + 1} of {len(self.sizes)}")
        self.previous.setEnabled(self.page_index > 0)
        self.next.setEnabled(self.page_index + 1 < len(self.sizes))
        self.slide_summary.setText(
            self._summary_text(slide.summary, self.analysis.publication)
            if slide and self.analysis
            else "No saved summary is available for this page."
        )
        self.action_table.setRowCount(0)
        self.action_detail.clear()
        self.evidence_choice.clear()
        self.action_rows = slide.actions if slide else ()
        for index, action in enumerate(self.action_rows):
            self.action_table.insertRow(index)
            name = action.voice_name or action.purpose
            for column, text in enumerate(
                (
                    name,
                    action.action_type.replace("draw_", "").replace("_", " ").title(),
                    _action_status(action, self.source_format),
                )
            ):
                # The name cell has its own label and edit button. An item with
                # text would also be painted beneath that transparent widget.
                item = QTableWidgetItem("" if column == 0 else text)
                item.setToolTip(text)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, index)
                self.action_table.setItem(index, column, item)
            name_cell = QWidget()
            name_layout = QHBoxLayout(name_cell)
            name_layout.setContentsMargins(8, 0, 4, 0)
            name_layout.setSpacing(6)
            name_label = QLabel(name)
            name_label.setTextFormat(Qt.TextFormat.PlainText)
            name_label.setWordWrap(True)
            name_label.setMinimumWidth(0)
            name_label.setToolTip(name)
            name_layout.addWidget(name_label, 1)
            edit_name = QToolButton()
            edit_name.setText("✎")
            edit_name.setObjectName("editActionNameButton")
            edit_name.setFixedSize(28, 28)
            edit_name.setToolTip("Edit the name Buddy recognizes for this action")
            edit_name.setAccessibleName(f"Edit name for action {index + 1}")
            edit_name.clicked.connect(lambda _checked=False, row=index: self.edit_action_name(row))
            name_layout.addWidget(edit_name)
            self.action_table.setCellWidget(index, 0, name_cell)
            controls = QWidget(self.action_table.viewport())
            controls_layout = QHBoxLayout(controls)
            controls_layout.setContentsMargins(4, 2, 4, 2)
            controls_layout.setSpacing(6)
            if action.manual_approved:
                approval_button = QPushButton("Remove approval", controls)
                approval_button.setToolTip(
                    "Remove your manual approval. The automatic validation result is unchanged."
                )
            elif action.usable:
                approval_button = QPushButton("Ready", controls)
                approval_button.setEnabled(False)
                approval_button.setToolTip("This action passed automatic validation.")
            else:
                approval_button = QPushButton("Validate", controls)
                approval_button.setToolTip(
                    "Manually approve this action for use in Present, even if automatic checks "
                    "rejected or could not verify it."
                )
            approval_button.setObjectName("manualActionApprovalButton")
            approval_button.ensurePolished()
            approval_button.setMinimumWidth(max(118, approval_button.sizeHint().width()))
            approval_button.setAccessibleName(
                f"{'Remove manual approval for' if action.manual_approved else 'Validate'} "
                f"action {index + 1}"
            )
            approval_button.clicked.connect(
                lambda _checked=False, row=index: self.toggle_manual_approval(row)
            )
            controls_layout.addWidget(approval_button)
            detail_button = QPushButton("Details", controls)
            detail_button.setObjectName("actionDetailsButton")
            detail_button.ensurePolished()
            detail_button.setMinimumWidth(max(100, detail_button.sizeHint().width()))
            self.action_table.setColumnWidth(
                3,
                # Both buttons, the cell's margins and spacing, and the item's side padding;
                # the widest row sets the column, so a later, narrower row never clips it.
                max(
                    260,
                    approval_button.minimumWidth() + detail_button.minimumWidth() + 48,
                    self.action_table.columnWidth(3) if index else 0,
                ),
            )
            detail_button.setAccessibleName(f"Details for action {index + 1}")
            detail_button.clicked.connect(
                lambda _checked=False, row=index: self.show_action_details(row)
            )
            controls_layout.addWidget(detail_button)
            self.action_table.setCellWidget(index, 3, controls)
            self.action_table.setRowHeight(index, 64)
        if self.action_rows:
            self.action_table.selectRow(
                next(
                    (
                        i
                        for i, action in enumerate(self.action_rows)
                        if action.instance_id == selected_action
                    ),
                    0,
                )
            )
        else:
            self.action_detail.setPlainText("No generated actions are available for this slide.")
        self.actions_title.setText(
            f"Suggested actions · {sum(a.usable for a in self.action_rows)} ready "
            f"/ {len(self.action_rows)} total"
        )
        self.action_table.fit_rows()
        # Selecting the first row can emit itemSelectionChanged and set its region,
        # but the old unconditional clear here erased that overlay immediately. When
        # there was only one action, clicking the already-selected row emitted no new
        # selection event, so its bounding box appeared impossible to show.
        if self.action_rows:
            self.action_selected()
        else:
            self.preview.set_page(self.image, None)
        self.action_table.setAccessibleDescription(
            f"{len(self.action_rows)} actions on slide {self.page_index + 1}"
        )
        self._update_check_progress()

    def action_selected(self) -> None:
        self.run_powerpoint.setEnabled(False)
        self.visual_qa_button.setEnabled(False)
        self.evidence_choice.clear()
        self.open_evidence.setEnabled(False)
        row = self.action_table.currentRow()
        if not 0 <= row < len(self.action_rows):
            self.preview.set_page(self.image, None)
            return
        action = self.action_rows[row]
        self._show_recheck(action)
        self.details_toggle.setChecked(False)
        self.action_status.setText(
            "Ready for direct screen zoom. This reference stays full-size; zoom resets when "
            "you switch away from PowerPoint or choose Reset zoom."
            if self.source_format == "pptx"
            and action.usable
            and action.action_type == "zoom_region"
            else "Ready to run on this slide."
            if action.usable
            else "This selection is too large to fit at a magnified level."
            if "powerpoint_zoom_target_too_large" in action.reasons
            else "This zoom was checked with an older version and needs a new validation."
            if "zoom_requires_fitted_view_revalidation" in action.reasons
            else "Save and close desktop PowerPoint. Buddy will automatically recheck this "
            "action; reopen Review to see the updated result."
            if "powerpoint_worker_busy_use_dedicated_session" in action.reasons
            else "This action needs a quick check on this PC. Choose Check on this PC above; "
            "Buddy runs it once in PowerPoint and the server verifies the screenshots."
            if self.source_format == "pptx"
            and action.state in {"candidate", "validated"}
            and not action.semantic_verified
            else "Buddy is checking this action automatically. It becomes Ready if it passes."
            if action.state in {"candidate", "validated"} and not action.semantic_verified
            else "This action is off. Open Details to see why; a failed check can be run "
            "again with Check again."
        )
        x, y, width, height = action.region
        slide = self.analysis.slides[self.page_index] if self.analysis else None
        self.preview.set_page(
            self.image,
            None
            if self.source_format == "pptx" and action.action_type != "zoom_region"
            else action.region,
            (slide.width, slide.height) if slide and self.source_format == "pptx" else None,
        )
        self.run_powerpoint.setEnabled(
            self.source_format == "pptx"
            and self._pptx_session is not None
            and action.usable
            and not self.runner.busy
        )
        self.correction_panel.setEnabled(
            action.raw is not None and bool(self.token()) and not self.runner.busy
        )
        if slide is not None:
            self.region_inputs[0].setMaximum(slide.width)
            self.region_inputs[1].setMaximum(slide.height)
            self.region_inputs[2].setMaximum(max(0.01, slide.width - x))
            self.region_inputs[3].setMaximum(max(0.01, slide.height - y))
        for field, value in zip(self.region_inputs, action.region, strict=True):
            field.blockSignals(True)
            field.setValue(value)
            field.blockSignals(False)
        validation = (
            f"\nValidation profile: {action.profile}\nValidator: {action.validator_version}\n"
            f"Renderer: {action.renderer_version}\nValidation record: "
            f"{action.validation_id or 'not yet validated'}"
        )
        slide_id = self.analysis.slides[self.page_index].slide_id if self.analysis else "unknown"
        units = "PowerPoint slide points" if self.source_format == "pptx" else "PDF source pixels"
        status = _action_status(action, self.source_format)
        lines = [
            f"Name Buddy recognizes: {action.voice_name or action.purpose}",
            *([f"Generated purpose: {action.purpose}"] if action.voice_name else []),
            f"Type: {action.action_type}",
            f"Version: {action.version}",
            f"Target: slide {self.page_index + 1} ({slide_id})",
            f"Region ({units}): x={x:g}, y={y:g}, width={width:g}, height={height:g}",
            f"Status: {status} · {'usable' if action.usable else 'not usable'}",
            f"Automatic validation: {action.state} · semantic verification "
            f"{'passed' if action.semantic_verified else 'not passed'}",
            f"Validation kind: {action.validation_kind}",
            "Correction: geometry adjusted and revalidated"
            if action.corrected
            else "Correction: original geometry",
            f"Verified runtime: {action.runtime_platform or 'not recorded'}"
            + (f" · Office {action.runtime_version}" if action.runtime_version else ""),
        ]
        if action.reasons:
            lines.append("Validation notes: " + "; ".join(action.reasons))
        lines.append(validation.strip())
        self.action_detail.setPlainText("\n".join(lines))
        attempts: Counter[str] = Counter()
        for evidence in action.evidence:
            attempts[evidence.kind] += 1
            attempt = (
                f"Attempt {attempts[evidence.kind]} · "
                if evidence.kind in {"before_image", "after_image"}
                else ""
            )
            self.evidence_choice.addItem(
                f"{attempt}{evidence.kind.replace('_', ' ')} · {evidence.sha256[:12]}", evidence
            )
        self.open_evidence.setEnabled(bool(action.evidence and action.validation_id))

    def show_action_details(self, row: int) -> None:
        show = self.action_table.currentRow() != row or not self.details_panel.isVisible()
        self.action_table.selectRow(row)
        self.details_toggle.setChecked(show)

    def _close_evidence(self) -> None:
        dialog, self._evidence_dialog = self._evidence_dialog, None
        if dialog is not None:
            dialog.close()
            dialog.deleteLater()

    def load_evidence(self) -> None:
        row = self.action_table.currentRow()
        if self.runner.busy or not 0 <= row < len(self.action_rows):
            return
        action = self.action_rows[row]
        evidence = self.evidence_choice.currentData()
        validation_id = action.validation_id
        access = self.token()
        if evidence is None or validation_id is None or access is None:
            return
        service = ReviewService(self.config, access)
        generation = self.generation
        self.request_generation = generation
        self.pending_operation = "evidence"
        self.notice.setText("Loading execution proof…")
        self.open_evidence.setEnabled(False)
        self.activity_changed.emit(True)

        def work() -> EvidenceResult | LibraryAccessExpired:
            try:
                content, mime = service.evidence(
                    validation_id,
                    evidence.id,
                    evidence.sha256,
                    visual=action.validator_version == "desktop-preflight-1",
                )
                return EvidenceResult(evidence.kind, content, mime)
            except LibraryAccessExpired as exc:
                return exc

        self.runner.submit(work)

    def _show_evidence(self, result: EvidenceResult) -> None:
        self._close_evidence()
        dialog = QDialog(self)
        dialog.setWindowTitle("Execution proof · " + result.kind.replace("_", " ").title())
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        introduction = QLabel(
            "Actual audience viewport before or after this action."
            if result.mime == "image/png"
            else "Execution report: checks performed and the reason for this action's availability."
        )
        introduction.setWordWrap(True)
        layout.addWidget(introduction)
        if result.mime == "image/png":
            buffer = QBuffer()
            buffer.setData(QByteArray(result.content))
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            dimensions = reader.size()
            if (
                not dimensions.isValid()
                or dimensions.width() > 8192
                or dimensions.height() > 8192
                or dimensions.width() * dimensions.height() > 16_777_216
            ):
                buffer.close()
                self.notice.setText("Evidence unavailable: the image exceeds its display limit.")
                return
            image = reader.read()
            buffer.close()
            if (
                image.isNull()
                or image.width() != dimensions.width()
                or image.height() != dimensions.height()
            ):
                self.notice.setText("Evidence unavailable: the image is invalid.")
                return
            preview = QLabel()
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setPixmap(
                QPixmap.fromImage(image).scaled(
                    720,
                    480,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            layout.addWidget(preview, 1)
        else:
            text = QPlainTextEdit()
            text.setReadOnly(True)
            try:
                value = json.loads(result.content)
                text.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
            except (ValueError, UnicodeDecodeError):
                text.setPlainText("Evidence report is not valid JSON.")
            layout.addWidget(text, 1)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        self._evidence_dialog = dialog
        self.notice.setText("Execution proof loaded.")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def shutdown(self) -> None:
        self.closing = True
        self.clear_private()
        self.runner.stop()
