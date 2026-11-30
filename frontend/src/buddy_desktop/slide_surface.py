"""Real raster slide surface and deterministic canonical-to-viewport mapping."""

from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QThread, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPaintEvent, QPolygonF
from PySide6.QtWidgets import QWidget

from buddy_desktop.action_motion import (
    PEN_LENGTH_LINES,
    PEN_OPACITY,
    PEN_RGB,
    PEN_TOTAL_MS,
    PenBand,
    pen_bands,
    pen_lift,
    pen_tip,
    seed_for,
    stroke_outline,
    trimmed,
)
from buddy_desktop.pen_tool import paint_highlighter
from buddy_desktop.slide_contract import Region, Slide

# Buddy orange, multiplied onto the slide so text under the stroke stays crisp.
PEN_COLOR = QColor(*PEN_RGB, round(255 * PEN_OPACITY))


@dataclass(frozen=True)
class Mapping:
    scale: float
    offset_x: float
    offset_y: float
    device_ratio: float

    def point(self, x: float, y: float, *, device: bool = False) -> QPointF:
        ratio = self.device_ratio if device else 1.0
        return QPointF(
            (self.offset_x + x * self.scale) * ratio, (self.offset_y + y * self.scale) * ratio
        )


def viewport_mapping(region: Region, width: float, height: float, dpr: float = 1) -> Mapping:
    """Qt uses logical pixels; multiply the *entire* mapping by DPR for device pixels."""
    import math

    values = (region.x, region.y, region.width, region.height, width, height, dpr)
    if not all(math.isfinite(value) for value in values) or min(values[2:]) <= 0:
        raise ValueError("Mapping needs finite positive dimensions and device ratio.")
    scale = min(width / region.width, height / region.height)
    return Mapping(
        scale,
        (width - region.width * scale) / 2 - region.x * scale,
        (height - region.height * scale) / 2 - region.y * scale,
        dpr,
    )


class SlideSurface(QWidget):
    """A bounded camera: contain the requested region, clip to the slide, preserve aspect."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("Slide presentation")
        self.setMinimumSize(1, 1)
        self._image = QImage()
        self._slide: Slide | None = None
        self._region: Region | None = None
        self._highlight: Region | None = None
        # Live presenting draws highlights as an animated pen stroke (#270). Validation and
        # preflight keep the classic translucent box their pixel checks expect.
        self.pen_highlights = False
        self._pen_progress = 1.0
        self._pen_opacity = 0.0
        self._pen_bands: tuple[PenBand, ...] = ()
        self._pen = QVariantAnimation(self)
        self._pen.setStartValue(0.0)
        self._pen.setEndValue(1.0)
        self._pen.setDuration(PEN_TOTAL_MS)
        self._pen.setEasingCurve(QEasingCurve.Type.Linear)  # Each stroke eases on its own.
        self._pen.valueChanged.connect(self._pen_frame)
        self.setAutoFillBackground(False)

    def _pen_frame(self, value: object) -> None:
        self._pen_progress, self._pen_opacity = pen_lift(
            float(value) * PEN_TOTAL_MS  # type: ignore[arg-type]
        )
        self.update()

    def _finish_pen(self) -> None:
        """Any new action ends a running stroke in its final state."""
        self._pen.stop()
        self._pen_progress = 1.0
        self._pen_opacity = 0.0

    def check_thread(self) -> None:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Slide state must only be accessed on its Qt thread.")

    @property
    def region(self) -> Region | None:
        return self._region

    @property
    def slide(self) -> Slide | None:
        return self._slide

    @property
    def highlight(self) -> Region | None:
        return self._highlight

    def commit(self, slide: Slide, image: QImage, region: Region) -> None:
        self.check_thread()
        self._finish_pen()
        self._slide, self._image, self._region = slide, image, region
        self._highlight = None
        self.setAccessibleDescription(f"Slide {slide.slide_id}")
        self.update()

    def reset(self) -> None:
        self.check_thread()
        if self._slide is not None:
            self._finish_pen()
            self._region = self._slide.full
            self._highlight = None
            self.update()

    def clear(self) -> None:
        self.check_thread()
        self._finish_pen()
        self._image = QImage()
        self._slide = self._region = self._highlight = None
        self.update()

    def set_highlight(self, region: Region) -> None:
        self.check_thread()
        self._finish_pen()
        self._highlight = region
        if self.pen_highlights and self._slide is not None:
            self._pen_bands = tuple(
                self._ink_trimmed(band) for band in pen_bands(region, self._slide.height)
            )
            self._pen_progress, self._pen_opacity = 0.0, 1.0
            self._pen.start()
        self.update()

    def set_region(self, region: Region) -> None:
        self.check_thread()
        self._finish_pen()
        self._region = region
        self.update()

    def mapping(self) -> Mapping | None:
        if self._region is None or self.width() <= 0 or self.height() <= 0:
            return None
        return viewport_mapping(self._region, self.width(), self.height(), self.devicePixelRatioF())

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))
        mapping = self.mapping()
        if mapping is None or self._slide is None:
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(mapping.offset_x, mapping.offset_y)
        painter.scale(mapping.scale, mapping.scale)
        painter.drawImage(QRectF(0, 0, self._slide.width, self._slide.height), self._image)
        if self._highlight is not None and self.pen_highlights:
            self._paint_pen(painter, self._highlight)
        elif self._highlight is not None:
            highlight = self._highlight
            color = QColor("#FFEB3B")
            color.setAlpha(90)
            painter.fillRect(
                QRectF(highlight.x, highlight.y, highlight.width, highlight.height), color
            )

    def _paint_pen(self, painter: QPainter, highlight: Region) -> None:
        assert self._slide is not None
        seed = seed_for(highlight)
        path = QPainterPath()
        for index, band in enumerate(self._pen_bands):
            outline = stroke_outline(band.region, band.progress(self._pen_progress), seed + index)
            if outline:
                path.addPolygon(QPolygonF([QPointF(x, y) for x, y in outline]))
                path.closeSubpath()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
        painter.fillPath(path, PEN_COLOR)
        tip = pen_tip(self._pen_bands, self._pen_progress)
        if tip is not None and self._pen_opacity > 0:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            x, y, line = tip
            paint_highlighter(painter, QPointF(x, y), line * PEN_LENGTH_LINES, self._pen_opacity)

    def _ink_trimmed(self, band: PenBand) -> PenBand:
        """Shorten a stroke to the text on its line, sampling the slide raster sparsely."""
        if self._slide is None or self._image.isNull():
            return band
        sx = self._image.width() / self._slide.width
        sy = self._image.height() / self._slide.height
        r = band.region
        x0, x1 = max(0, int(r.x * sx)), min(self._image.width() - 1, int((r.x + r.width) * sx))
        rows = [int((r.y + r.height * f) * sy) for f in (0.3, 0.45, 0.6, 0.75)]
        rows = [y for y in rows if 0 <= y < self._image.height()]
        if not rows or x1 <= x0:
            return band
        background = self._image.pixelColor(x0, rows[0]).lightness()
        step = max(1, (x1 - x0) // 400)
        inked = [
            x
            for x in range(x0, x1 + 1, step)
            if any(abs(self._image.pixelColor(x, y).lightness() - background) > 60 for y in rows)
        ]
        if not inked:
            return band
        pad = r.height * 0.4
        return trimmed(band, inked[0] / sx - pad, inked[-1] / sx + pad)
