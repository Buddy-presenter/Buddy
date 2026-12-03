"""Reusable, accessible shell views. Domain workflows are separate features."""

import math

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from buddy_desktop.visuals import BuddyMark, command, icon, mascot_image

ORANGE = "#F5843D"
TRACK = "#1F1107"


def _progress_gradient(rect: QRectF) -> QLinearGradient:
    # Buddy orange, deepening to its pressed shade: progress is the only gradient (#288).
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0.0, QColor("#DE6F2B"))
    gradient.setColorAt(1.0, QColor(ORANGE))
    return gradient


class ProgressRing(QWidget):
    """A compact donut for per-row progress; the count is always shown as text too."""

    def __init__(self, parent: QWidget | None = None, *, size: int = 18) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._done, self._total = 0, 0

    def set_progress(self, done: int, total: int) -> None:
        self._done, self._total = max(0, done), max(0, total)
        self.setAccessibleDescription(f"{self._done} of {self._total} checked")
        self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        paint_ring(painter, QRectF(self.rect()), self._done, self._total)
        painter.end()


def paint_ring(painter: QPainter, bounds: QRectF, done: int, total: int) -> None:
    """Draw the progress donut into bounds; shared by widgets and item delegates."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    width = max(2.0, bounds.width() / 7)
    rect = bounds.adjusted(width / 2, width / 2, -width / 2, -width / 2)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(TRACK), width))
    painter.drawEllipse(rect)
    if total:
        pen = QPen(QBrush(_progress_gradient(rect)), width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, round(-360 * 16 * min(1.0, max(0, done) / total)))
    painter.restore()


class ProgressStrip(QWidget):
    """A slim determinate bar for wide surfaces such as the Review action list."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._fraction = 0.0

    def set_progress(self, done: int, total: int) -> None:
        self._fraction = min(1.0, done / total) if total else 0.0
        self.setAccessibleDescription(f"{done} of {total} checked")
        self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(self.rect())
        radius = rect.height() / 2
        painter.setBrush(QColor(TRACK))
        painter.drawRoundedRect(rect, radius, radius)
        if self._fraction:
            filled = QRectF(
                rect.x(), rect.y(), max(rect.height(), rect.width() * self._fraction), rect.height()
            )
            painter.setBrush(QBrush(_progress_gradient(rect)))
            painter.drawRoundedRect(filled, radius, radius)
        painter.end()


class LiveOrb(BuddyMark):
    """Buddy with an orange glow: the one bold element of the interface (#288).

    It breathes while Buddy is listening and flares once when Buddy acts on what was said.
    Under reduced motion the glow holds still at the same strength.
    """

    BREATH_SECONDS = 2.4

    def __init__(self, size: int = 96, parent: QWidget | None = None) -> None:
        super().__init__(size, parent)
        self.listening = False
        self._flare = 0.0
        self._phase = 0.0
        self._motion = QTimer(self)
        self._motion.setInterval(33)
        self._motion.timeout.connect(self._step)

    def set_listening(self, listening: bool) -> None:
        self.listening = listening
        self._sync()
        self.update()

    def flare(self) -> None:
        self._flare = 1.0
        self._sync()
        self.update()

    def set_activity(self, active: bool) -> None:
        super().set_activity(active)
        # The base class spins its own arc; this widget draws its activity in paintEvent.
        self.timer.stop()
        self._sync()

    def _sync(self) -> None:
        moving = (self.listening or self._flare > 0 or self.active) and not self.reduced_motion
        if moving and self.isVisible():
            self._motion.start()
        else:
            self._motion.stop()
            if self.reduced_motion:
                self._flare = 0.0

    def _step(self) -> None:
        self._phase = (self._phase + 0.033 / self.BREATH_SECONDS) % 1.0
        self._flare = max(0.0, self._flare - 0.035)
        if not (self.listening or self._flare > 0 or self.active):
            self._motion.stop()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        center = bounds.center()
        radius = bounds.width() / 2
        strength = 0.18
        if self.listening:
            breath = 0.5 - 0.5 * math.cos(self._phase * 2 * math.pi)
            strength = 0.42 if self.reduced_motion else 0.34 + 0.18 * breath
        strength += 0.45 * self._flare
        glow = QRadialGradient(center, radius)
        color = QColor(ORANGE)
        color.setAlphaF(min(1.0, strength))
        glow.setColorAt(0.45, color)
        color.setAlphaF(min(1.0, strength) * 0.35)
        glow.setColorAt(0.72, color)
        color.setAlphaF(0.0)
        glow.setColorAt(1.0, color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(bounds)
        ratio = self.devicePixelRatioF()
        face = round(bounds.width() * 0.58)
        pixels = round(face * ratio)
        pixmap = QPixmap.fromImage(mascot_image(pixels, round(pixels * 0.06) + round(ratio)))
        pixmap.setDevicePixelRatio(ratio)
        painter.drawPixmap(QPointF(center.x() - face / 2, center.y() - face / 2), pixmap)
        if self.active:
            pen = QPen(QColor(ORANGE), max(2.0, bounds.width() / 48))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring = QRectF(
                center.x() - face / 2 - 6, center.y() - face / 2 - 6, face + 12, face + 12
            )
            start = 90 if self.reduced_motion else round(self._phase * 360)
            painter.drawArc(ring, start * 16, 100 * 16)
        painter.end()


def _step_icon(number: int, current: bool) -> QIcon:
    """A numbered disc for the journey: filled orange when it is the current step."""
    size = 44
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    disc = QRectF(2, 2, size - 4, size - 4)
    if current:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ORANGE))
    else:
        painter.setPen(QPen(QColor("#6B3714"), 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(disc)
    font = painter.font()
    font.setPixelSize(22)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#000000" if current else "#FFFFFF"))
    painter.drawText(disc, Qt.AlignmentFlag.AlignCenter, str(number))
    painter.end()
    return QIcon(pixmap)


class JourneyBar(QWidget):
    """Upload, review, present: where this deck is in Buddy's workflow (#288)."""

    step_requested = Signal(int)
    STEPS = (
        ("Upload", 1, "Upload a deck and let Buddy prepare it (Library)"),
        ("Review", 2, "Check the zooms and highlights Buddy prepared"),
        ("Present", 3, "Present while Buddy listens and moves the slides"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("journey")
        self.setAccessibleName("Presentation steps")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.steps: list[QPushButton] = []
        for number, (name, route, detail) in enumerate(self.STEPS, start=1):
            if number > 1:
                link = QFrame()
                link.setFixedSize(14, 1)
                link.setStyleSheet("background: #6B3714;")
                layout.addWidget(link, alignment=Qt.AlignmentFlag.AlignVCenter)
            button = QPushButton(name)
            button.setObjectName("journeyStep")
            button.setAccessibleName(f"Step {number}: {name}")
            button.setToolTip(detail)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIconSize(QSize(20, 20))
            button.setProperty("route", route)
            button.clicked.connect(lambda _checked=False, r=route: self.step_requested.emit(r))
            layout.addWidget(button)
            self.steps.append(button)
        self.set_route(0)

    def set_route(self, route: int) -> None:
        for number, button in enumerate(self.steps, start=1):
            current = button.property("route") == route
            button.setProperty("current", current)
            button.setIcon(_step_icon(number, current))
            button.style().unpolish(button)
            button.style().polish(button)


class StatusLabel(QLabel):
    """Progress and errors that take no space when there is nothing to say."""

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setVisible(bool(text))


class StatePanel(QWidget):
    """One consistent surface for loading, unavailable, success, and error states."""

    retry_requested = Signal()
    state_changed = Signal()

    def __init__(self, parent: QWidget | None = None, *, centered: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("statePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        alignment = Qt.AlignmentFlag.AlignHCenter if centered else Qt.AlignmentFlag.AlignLeft
        layout = QVBoxLayout(self)
        if centered:
            layout.setContentsMargins(24, 40, 24, 8)
        else:
            layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.title = QLabel()
        self.title.setObjectName("stateTitle" if centered else "sectionTitle")
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.message = QLabel()
        self.message.setObjectName("muted")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        for label in (self.title, self.message):
            label.setAlignment(alignment)
        self.retry = QPushButton("Try again")
        command(self.retry, "refresh-cw")
        self.retry.setAccessibleName("Retry backend connection")
        self.retry.clicked.connect(self.retry_requested.emit)
        layout.addWidget(self.title)
        layout.addWidget(self.message)
        layout.addSpacing(10)
        layout.addWidget(self.retry, alignment=alignment)

    def show_state(self, title: str, message: str, *, retry: bool = False) -> None:
        self.title.setText(title)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.setAccessibleName(title)
        self.setAccessibleDescription(message)
        self.retry.setVisible(retry)
        self.show()
        self.state_changed.emit()


class WheelGuard(QObject):
    """Scrolling over a closed drop-down or an unfocused number field scrolls the page.

    Without this, scrolling through Present over the microphone or language list
    silently changed it (and a language change stops the microphone).
    """

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel:
            return False
        guarded = (isinstance(watched, QComboBox) and not watched.view().isVisible()) or (
            isinstance(watched, QAbstractSpinBox) and not watched.hasFocus()
        )
        if guarded:
            # Ignored, so Qt offers the wheel to the parents and the page scrolls.
            event.ignore()
            return True
        return False


class Page(QWidget):
    """A routed page. The window header shows the route title, so pages do not repeat it."""

    def __init__(self, title: str, description: str) -> None:
        super().__init__()
        self.setAccessibleName(title)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(32, 8, 32, 28)
        self.body.setSpacing(16)
        introduction = QLabel(description)
        introduction.setObjectName("pageDescription")
        introduction.setWordWrap(True)
        introduction.setVisible(bool(description))
        self.body.addWidget(introduction)


def centered_column(parent_layout: QVBoxLayout, max_width: int) -> QVBoxLayout:
    """A column that fills the page up to max_width and stays horizontally centered."""
    column = QWidget()
    column.setMaximumWidth(max_width)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(column, 100)
    row.addStretch(1)
    parent_layout.addLayout(row)
    layout = QVBoxLayout(column)
    layout.setContentsMargins(0, 0, 0, 0)
    return layout


def group(title: str, parent_layout: QVBoxLayout) -> QVBoxLayout:
    """A titled, rounded settings group in the style of native preference panes."""
    heading = QLabel(title)
    heading.setObjectName("groupTitle")
    parent_layout.addWidget(heading)
    card = QWidget()
    card.setObjectName("group")
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    parent_layout.addWidget(card)
    return layout


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


class StartCard(QPushButton):
    """A whole-surface button: step number and icon, title and one line of detail."""

    def __init__(self, image: str, title: str, detail: str, *, step: int = 0) -> None:
        super().__init__()
        self.setObjectName("startCard")
        self.setAccessibleName(title)
        self.setAccessibleDescription(detail)
        self.setToolTip(detail)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(156)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        content = QVBoxLayout(self)
        content.setContentsMargins(20, 18, 20, 18)
        content.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(10)
        badges: list[QLabel] = []
        if step:
            number = QLabel(str(step))
            number.setObjectName("stepNumber")
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            top.addWidget(number)
            badges.append(number)
        top.addStretch()
        glyph = QLabel()
        glyph.setPixmap(icon(image, ORANGE).pixmap(QSize(22, 22)))
        top.addWidget(glyph)
        content.addLayout(top)
        content.addStretch()
        heading = QLabel(title)
        heading.setObjectName("cardTitle")
        content.addWidget(heading)
        self.detail = QLabel(detail)
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        content.addWidget(self.detail)
        for label in (glyph, heading, self.detail, *badges):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    # QPushButton sizes itself from text and icon only; size from the card content instead.
    def sizeHint(self) -> QSize:
        return QSize(260, 156)

    def minimumSizeHint(self) -> QSize:
        return QSize(150, 156)


# What a presenter says, and what Buddy does about it: the Home demo line (#294).
HOME_EXAMPLES = (
    ("Let's move on to the next slide.", "Moves to the next slide"),
    ("Can you zoom into the revenue chart?", "Zooms into the chart"),
    ("Retention held at 92% this year.", "Highlights the 92%"),
    ("Okay, back to the full slide.", "Shows the whole slide again"),
    ("Let's jump to the last slide.", "Goes to the last slide"),
    ("Who are our customers?", "Finds the customers slide"),
)
HOME_FEATURES = (
    (
        "presentation",
        "Moves on with you",
        "Say next slide, name a topic, or just start talking about it.",
        "“So, what does this cost us?”",
    ),
    (
        "scan",
        "Zooms into what you mention",
        "Charts, tables and figures fill the screen the moment you bring them up.",
        "“Look at the Q4 chart”",
    ),
    (
        "highlighter",
        "Highlights what matters",
        "The number or line you are talking about gets marked for the room.",
        "“We hired 20 people”",
    ),
)
HOME_PHRASES = (
    "next slide",
    "go back",
    "the last slide",
    "slide seven",
    "zoom into the chart",
    "highlight 48 million",
    "zoom out",
    "yalla, next",
)


def _home_label(text: str, name: str, *, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class _Flip(QWidget):
    """Children side by side on wide pages, stacked on narrow ones."""

    def __init__(self, wide: int, spacing: int = 16) -> None:
        super().__init__()
        self.wide = wide
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(spacing)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.box.setDirection(
            QBoxLayout.Direction.LeftToRight
            if event.size().width() >= self.wide
            else QBoxLayout.Direction.TopToBottom
        )
        super().resizeEvent(event)


class HomePage(Page):
    """Buddy's front page: what it is, how it works, and where to start (#288, #294)."""

    route_requested = Signal(int)

    def __init__(self, api_url: str) -> None:
        super().__init__("", "")
        self.setObjectName("homePage")
        self.body.setContentsMargins(32, 24, 32, 40)
        layout = centered_column(self.body, 1080)
        layout.setSpacing(0)

        # Hero: the promise, the two ways in, and Buddy itself, listening.
        hero = _Flip(860, 40)
        words = QWidget()
        text = QVBoxLayout(words)
        text.setContentsMargins(0, 24, 0, 24)
        text.setSpacing(0)
        text.addWidget(_home_label("YOUR LIVE SLIDE OPERATOR", "eyebrow"))
        text.addSpacing(14)
        title = _home_label("Just talk.\nBuddy runs the slides.", "heroTitle")
        text.addWidget(title)
        text.addSpacing(16)
        text.addWidget(
            _home_label(
                "Buddy listens while you present. It moves, zooms and highlights the moment "
                "you mean it, so you never reach for a clicker or say “next slide, please”.",
                "heroLead",
            )
        )
        text.addSpacing(26)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.hero_upload = QPushButton("Upload a deck")
        command(self.hero_upload, "upload", primary=True)
        self.hero_upload.setObjectName("heroAction")
        self.hero_upload.setAccessibleName("Upload a deck")
        self.hero_upload.setToolTip("Upload a PDF or PowerPoint to your library")
        self.hero_upload.clicked.connect(lambda: self.route_requested.emit(1))
        actions.addWidget(self.hero_upload)
        self.hero_present = QPushButton("Present a PDF")
        command(self.hero_present, "presentation")
        self.hero_present.setObjectName("heroAction")
        self.hero_present.setAccessibleName("Present a PDF now")
        self.hero_present.setToolTip("Open a PDF on this computer and present it with Buddy")
        self.hero_present.clicked.connect(lambda: self.route_requested.emit(3))
        actions.addWidget(self.hero_present)
        actions.addStretch()
        text.addLayout(actions)
        text.addSpacing(14)
        # Shows the open deck's position once slides are loaded.
        self.workspace_state = QLabel()
        self.workspace_state.setObjectName("badge")
        self.workspace_state.hide()
        text.addWidget(self.workspace_state)
        text.addStretch()
        hero.box.addWidget(words, 3)

        stage = QWidget()
        stage.setObjectName("heroStage")
        stage.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        stage.setMinimumWidth(300)
        stage_layout = QVBoxLayout(stage)
        stage_layout.setContentsMargins(24, 28, 24, 24)
        stage_layout.setSpacing(14)
        self.mascot = LiveOrb(150)
        self.mascot.set_listening(True)
        stage_layout.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignHCenter)
        # The demo line: something a presenter says, and what Buddy does about it.
        self.demo_said = _home_label("", "demoSaid")
        self.demo_said.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.demo_said.setAccessibleName("Example of what you can say")
        stage_layout.addWidget(self.demo_said)
        self.demo_did = _home_label("", "demoDid")
        self.demo_did.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.demo_did.setAccessibleName("What Buddy does")
        stage_layout.addWidget(self.demo_did)
        stage_layout.addStretch()
        hero.box.addWidget(stage, 2)
        layout.addWidget(hero)
        self._demo = 0
        self._show_demo()
        self.demo_timer = QTimer(self)
        self.demo_timer.setInterval(2800)
        self.demo_timer.timeout.connect(self._next_demo)
        self.demo_timer.start()

        # How it works: the real path of a deck, so it is numbered.
        layout.addSpacing(56)
        layout.addWidget(_home_label("HOW IT WORKS", "eyebrow"))
        layout.addSpacing(8)
        layout.addWidget(_home_label("Three steps from file to stage", "sectionHeading"))
        layout.addSpacing(20)
        steps = _Flip(760, 14)
        self.start_cards = steps.box
        self.library_action = StartCard(
            "upload",
            "Upload a deck",
            "PDF or PowerPoint. Buddy reads every slide and prepares its zooms and highlights.",
            step=1,
        )
        self.library_action.setProperty("lead", True)
        self.review_action = StartCard(
            "search",
            "Review the actions",
            "See what Buddy will zoom into and highlight on each slide, and adjust it.",
            step=2,
        )
        self.present_action = StartCard(
            "presentation",
            "Present with Buddy",
            "Start the microphone and talk. Buddy follows you, slide by slide.",
            step=3,
        )
        for button, route in (
            (self.library_action, 1),
            (self.review_action, 2),
            (self.present_action, 3),
        ):
            button.clicked.connect(lambda checked=False, row=route: self.route_requested.emit(row))
            steps.box.addWidget(button, 1)
        layout.addWidget(steps)

        # What Buddy does on the slide.
        layout.addSpacing(56)
        layout.addWidget(_home_label("ON YOUR SLIDES", "eyebrow"))
        layout.addSpacing(8)
        layout.addWidget(_home_label("It does what a great operator would", "sectionHeading"))
        layout.addSpacing(20)
        features = _Flip(760, 14)
        for glyph_name, heading, detail, example in HOME_FEATURES:
            tile = QWidget()
            tile.setObjectName("featureTile")
            tile.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(20, 20, 20, 20)
            tile_layout.setSpacing(8)
            glyph = QLabel()
            glyph.setPixmap(icon(glyph_name, ORANGE).pixmap(QSize(26, 26)))
            tile_layout.addWidget(glyph)
            tile_layout.addSpacing(4)
            tile_layout.addWidget(_home_label(heading, "cardTitle"))
            tile_layout.addWidget(_home_label(detail, "muted"))
            tile_layout.addStretch()
            tile_layout.addWidget(_home_label(example, "examplePhrase"))
            features.box.addWidget(tile, 1)
        layout.addWidget(features)

        # Say it your way: phrases that work, in plain words.
        layout.addSpacing(56)
        layout.addWidget(_home_label("SAY IT YOUR WAY", "eyebrow"))
        layout.addSpacing(8)
        layout.addWidget(
            _home_label("No commands to learn. Talk like you always do.", "sectionHeading")
        )
        layout.addSpacing(18)
        for row_phrases in (HOME_PHRASES[:4], HOME_PHRASES[4:]):
            row = QHBoxLayout()
            row.setSpacing(10)
            for phrase in row_phrases:
                row.addWidget(_home_label(f"“{phrase}”", "phraseChip", wrap=False))
            row.addStretch()
            layout.addLayout(row)
            layout.addSpacing(10)
        layout.addSpacing(30)
        layout.addWidget(
            _home_label(
                "Works with PDF and PowerPoint, in English, Arabic, French, German and Spanish.",
                "homeFooter",
            )
        )
        self.body.addStretch(1)

    def _show_demo(self) -> None:
        said, did = HOME_EXAMPLES[self._demo]
        self.demo_said.setText(f"“{said}”")
        self.demo_did.setText(did)

    def _next_demo(self) -> None:
        # Holds still under reduced motion, and costs nothing while Home is not shown.
        if self.mascot.reduced_motion or not self.isVisible():
            return
        self._demo = (self._demo + 1) % len(HOME_EXAMPLES)
        self._show_demo()
        self.mascot.flare()


class UnavailablePage(Page):
    def __init__(self, title: str, message: str) -> None:
        super().__init__(title, "")
        self.state = StatePanel(centered=True)
        self.state.show_state("This workspace is not available yet", message)
        self.body.addWidget(self.state)
        self.body.addStretch()


class SettingsPage(Page):
    save_requested = Signal(str)
    check_requested = Signal()

    def __init__(self, api_url: str, *, environment_override: bool) -> None:
        super().__init__("Settings", "")
        self.body.setSpacing(10)
        appearance = group("Appearance", self.body)
        self.reduce_motion = QCheckBox("Reduce motion")
        self.reduce_motion.setAccessibleName("Reduce mascot motion")
        appearance.addWidget(self.reduce_motion)
        motion_hint = QLabel("Keeps Buddy still while work is in progress.")
        motion_hint.setObjectName("caption")
        appearance.addWidget(motion_hint)
        mini = group("Buddy Mini", self.body)
        self.mini_corner = QComboBox()
        self.mini_corner.setAccessibleName("Buddy Mini screen corner")
        for corner_name, corner in (
            ("Bottom right", "bottom-right"),
            ("Bottom left", "bottom-left"),
            ("Top right", "top-right"),
            ("Top left", "top-left"),
        ):
            self.mini_corner.addItem(corner_name, corner)
        corner_label = QLabel("Screen corner")
        corner_label.setBuddy(self.mini_corner)
        mini.addWidget(corner_label)
        mini.addWidget(self.mini_corner)
        self.mini_auto_start = QCheckBox("Open Buddy Mini when presenting a saved deck")
        mini.addWidget(self.mini_auto_start)
        self.body.addSpacing(14)
        connection = group("Connection", self.body)
        label = QLabel("&Backend URL")
        connection.addWidget(label)
        self.url = QLineEdit(api_url)
        self.url.setAccessibleName("Backend URL")
        self.url.setPlaceholderText("https://your-buddy-backend.example")
        self.url.setEnabled(not environment_override)
        self.url.setMaxLength(2048)
        label.setBuddy(self.url)
        entry = QHBoxLayout()
        entry.setSpacing(8)
        entry.addWidget(self.url, 1)
        self.save = QPushButton("Save")
        command(self.save, "save", primary=True)
        self.save.setAccessibleName("Save settings")
        self.save.setEnabled(not environment_override)
        self.save.clicked.connect(lambda: self.save_requested.emit(self.url.text()))
        self.url.returnPressed.connect(self.save.click)
        entry.addWidget(self.save)
        connection.addLayout(entry)
        self.feedback = QLabel(
            "Managed by BUDDY_API_URL. Update the environment and restart to change it."
            if environment_override
            else "Use HTTPS, or HTTP for a local development server."
        )
        self.feedback.setObjectName("caption")
        self.feedback.setWordWrap(True)
        self.feedback.setAccessibleName("Settings status")
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        connection.addWidget(self.feedback)
        connection.addSpacing(6)
        connection.addWidget(divider())
        connection.addSpacing(6)
        status = QHBoxLayout()
        status.setSpacing(16)
        details = QVBoxLayout()
        details.setSpacing(2)
        self.connection = StatePanel()
        self.connection.show_state("Connection not checked", "Check that Buddy can reach it.")
        self.connection.retry_requested.connect(self.check_requested.emit)
        details.addWidget(self.connection)
        self.endpoint = QLabel()
        self.endpoint.setObjectName("caption")
        self.endpoint.setTextFormat(Qt.TextFormat.PlainText)
        self.endpoint.setAccessibleName("Configured backend address")
        self.endpoint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        details.addWidget(self.endpoint)
        status.addLayout(details, 1)
        self.check = QPushButton("Check connection")
        command(self.check, "wifi")
        self.check.clicked.connect(self.check_requested.emit)
        status.addWidget(self.check, alignment=Qt.AlignmentFlag.AlignTop)
        connection.addLayout(status)
        # The state's own retry replaces this command after a failure.
        self.connection.state_changed.connect(
            lambda: self.check.setVisible(not self.connection.retry.isVisibleTo(self.connection))
        )
        self._endpoint_url = api_url
        self.url.textChanged.connect(self._endpoint_visibility)
        self.set_endpoint(api_url)
        self.body.addStretch()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.set_endpoint(self._endpoint_url)

    def set_endpoint(self, url: str) -> None:
        self._endpoint_url = url
        self.endpoint.setToolTip(url)
        self.endpoint.setAccessibleDescription(url)
        prefix = "In use: "
        metrics = self.endpoint.fontMetrics()
        self.endpoint.setText(
            prefix
            + metrics.elidedText(
                url,
                Qt.TextElideMode.ElideMiddle,
                max(1, self.endpoint.width() - metrics.horizontalAdvance(prefix)),
            )
        )
        self._endpoint_visibility()

    def _endpoint_visibility(self, *_args: object) -> None:
        # Only worth showing while the field holds an unsaved, different address.
        self.endpoint.setVisible(self.url.text().strip().rstrip("/") != self._endpoint_url)
