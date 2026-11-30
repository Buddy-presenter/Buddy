"""Real raster slide surface and deterministic canonical-to-viewport mapping."""

from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QThread, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPaintEvent, QPolygonF
from PySide6.QtWidgets import QWidget

from buddy_desktop.action_motion import (
    HIGHLIGHT_FADE_MS,
    PEN_DURATION_MS,
    PEN_OPACITY,
    PEN_RGB,
    PenBand,
    lens_circle,
    lerp_region,
    pen_bands,
    seed_for,
    stroke_outline,
    trimmed,
    zoom_frame,
    zoom_total_ms,
)
from buddy_desktop.slide_contract import Region, Slide
from buddy_desktop.zoom_lens import paint_magnifier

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
        self._pen_bands: tuple[PenBand, ...] = ()
        self._pen_dark = False  # Dark slide area: paint over instead of multiplying.
        self._pen = QVariantAnimation(self)
        self._pen.setStartValue(0.0)
        self._pen.setEndValue(1.0)
        self._pen.setDuration(PEN_DURATION_MS)
        self._pen.setEasingCurve(QEasingCurve.Type.Linear)  # Each stroke eases on its own.
        self._pen.valueChanged.connect(self._pen_frame)
        # Live presenting eases the view between regions, and marks a zoom target with a
        # magnifying glass first (#270). ``region`` is always the decided target at once;
        # only what is on screen (``_display``) moves.
        self.animate_zoom = False
        self._display: Region | None = None
        self._camera_from: Region | None = None
        self._lens: tuple[float, float, float] | None = None
        self._lens_opacity = 0.0
        self._zooming_in = True
        # A removed (or replaced) highlight fades away instead of vanishing.
        self._fading: tuple[PenBand, ...] = ()
        self._fade_seed = 0
        self._fade_opacity = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setDuration(HIGHLIGHT_FADE_MS)
        self._fade.valueChanged.connect(self._fade_frame)
        self._camera = QVariantAnimation(self)
        self._camera.setStartValue(0.0)
        self._camera.setEndValue(1.0)
        self._camera.setEasingCurve(QEasingCurve.Type.Linear)  # Phases ease on their own.
        self._camera.valueChanged.connect(self._camera_frame)
        self.setAutoFillBackground(False)

    def _fade_frame(self, value: object) -> None:
        self._fade_opacity = float(value)  # type: ignore[arg-type]
        if self._fade_opacity <= 0:
            self._fading = ()
        self.update()

    def _fade_out_highlight(self) -> None:
        """Let the current pen highlight fade; its state is already gone."""
        self._fade.stop()
        self._fading, self._fade_opacity = (), 0.0
        if self.pen_highlights and self._highlight is not None and self._pen_bands:
            self._fading, self._fade_seed = self._pen_bands, seed_for(self._highlight)
            self._fade_opacity = 1.0
            self._fade.start()

    def _stop_fade(self) -> None:
        self._fade.stop()
        self._fading, self._fade_opacity = (), 0.0

    def _camera_frame(self, value: object) -> None:
        if self._camera_from is None or self._region is None:
            return
        with_lens = self._lens is not None
        elapsed = float(value) * zoom_total_ms(with_lens)  # type: ignore[arg-type]
        frame = zoom_frame(elapsed, with_lens, self._zooming_in)
        self._display = lerp_region(self._camera_from, self._region, frame.camera)
        self._lens_opacity = frame.lens
        if float(value) >= 1.0:  # type: ignore[arg-type]
            self._finish_camera()
        self.update()

    def _finish_camera(self) -> None:
        """Rest at the decided view; a new action never waits for a camera move."""
        self._camera.stop()
        self._display = self._camera_from = self._lens = None
        self._lens_opacity = 0.0

    def _move_camera(self, target: Region) -> None:
        start = self._display or self._region
        self._finish_camera()
        self._region = target
        if not self.animate_zoom or self._slide is None or start is None or start == target:
            return
        zooming_in = target.width * target.height < start.width * start.height
        self._camera_from = start
        self._display = start
        self._zooming_in = zooming_in
        # The glass marks the area being zoomed into, or (zooming out) the area just left.
        marked = target if zooming_in else start
        self._lens = (
            lens_circle(marked, self._slide.width, self._slide.height)
            if marked != self._slide.full
            else None
        )
        self._camera.setDuration(zoom_total_ms(self._lens is not None))
        self._camera.start()

    def _pen_frame(self, value: object) -> None:
        self._pen_progress = float(value)  # type: ignore[arg-type]
        self.update()

    def _finish_pen(self) -> None:
        """Any new action ends a running stroke in its final state."""
        self._pen.stop()
        self._pen_progress = 1.0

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
        self._finish_camera()
        self._stop_fade()  # A new slide replaces everything at once.
        self._slide, self._image, self._region = slide, image, region
        self._highlight = None
        self.setAccessibleDescription(f"Slide {slide.slide_id}")
        self.update()

    def reset(self) -> None:
        self.check_thread()
        if self._slide is not None:
            self._finish_pen()
            self._fade_out_highlight()
            self._move_camera(self._slide.full)
            self._highlight = None
            self.update()

    def clear(self) -> None:
        self.check_thread()
        self._finish_pen()
        self._finish_camera()
        self._stop_fade()
        self._image = QImage()
        self._slide = self._region = self._highlight = None
        self.update()

    def set_highlight(self, region: Region) -> None:
        self.check_thread()
        self._finish_pen()
        self._fade_out_highlight()  # The previous highlight fades while the new one draws.
        self._highlight = region
        if self.pen_highlights and self._slide is not None:
            self._pen_bands = tuple(
                self._ink_trimmed(band) for band in pen_bands(region, self._slide.height)
            )
            self._pen_dark = self._is_dark(region)
            self._pen_progress = 0.0
            self._pen.start()
        self.update()

    def set_region(self, region: Region) -> None:
        self.check_thread()
        self._finish_pen()
        self._move_camera(region)
        self.update()

    def mapping(self) -> Mapping | None:
        """The view on screen now (mid-move while the camera eases)."""
        shown = self._display or self._region
        if shown is None or self.width() <= 0 or self.height() <= 0:
            return None
        return viewport_mapping(shown, self.width(), self.height(), self.devicePixelRatioF())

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
        if self._fading and self._fade_opacity > 0:
            self._paint_fading(painter)
        if self._highlight is not None and self.pen_highlights:
            self._paint_pen(painter, self._highlight)
        elif self._highlight is not None:
            highlight = self._highlight
            color = QColor("#FFEB3B")
            color.setAlpha(90)
            painter.fillRect(
                QRectF(highlight.x, highlight.y, highlight.width, highlight.height), color
            )
        if self._lens is not None and self._lens_opacity > 0:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            paint_magnifier(
                painter, self._slide.width, self._slide.height, self._lens, self._lens_opacity
            )

    def _pen_mode(self, painter: QPainter) -> None:
        """Multiply keeps text crisp on light slides but vanishes on dark ones, where the
        ink is laid over the slide instead (like a highlighter's glow on a dark page)."""
        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceOver
            if self._pen_dark
            else QPainter.CompositionMode.CompositionMode_Multiply
        )

    def _is_dark(self, region: Region) -> bool:
        """Sample the slide under the highlight: mostly dark means a dark background."""
        if self._slide is None or self._image.isNull():
            return False
        sx = self._image.width() / self._slide.width
        sy = self._image.height() / self._slide.height
        values = []
        for i in range(12):
            for j in range(4):
                x = int((region.x + region.width * (i + 0.5) / 12) * sx)
                y = int((region.y + region.height * (j + 0.5) / 4) * sy)
                if 0 <= x < self._image.width() and 0 <= y < self._image.height():
                    values.append(self._image.pixelColor(x, y).lightnessF())
        if not values:
            return False
        values.sort()
        return values[len(values) // 2] < 0.35  # The median ignores the text strokes.

    def _paint_fading(self, painter: QPainter) -> None:
        path = QPainterPath()
        for index, band in enumerate(self._fading):
            outline = stroke_outline(band.region, 1.0, self._fade_seed + index)
            if outline:
                path.addPolygon(QPolygonF([QPointF(x, y) for x, y in outline]))
                path.closeSubpath()
        color = QColor(PEN_COLOR)
        color.setAlphaF(PEN_COLOR.alphaF() * self._fade_opacity)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._pen_mode(painter)
        painter.fillPath(path, color)
        painter.restore()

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
        self._pen_mode(painter)
        painter.fillPath(path, PEN_COLOR)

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
