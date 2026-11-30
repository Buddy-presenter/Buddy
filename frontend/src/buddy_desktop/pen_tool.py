"""The highlighter Buddy draws with (#270): one Qt drawing shared by both presenting modes.

PDF mode paints it straight onto the slide surface; PowerPoint mode uses a PNG rendered from
the same drawing, so the pen looks identical in both. It is a chisel-tip highlighter in Buddy
orange, held at a slant with its ink tip touching the end of the stroke.
"""

import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPolygonF

from buddy_desktop.action_motion import PEN_RGB

# The pen points down-left at the page: its body rises up and to the right of the tip.
ANGLE_DEGREES = -40.0
_INK = QColor(*PEN_RGB)
_BODY_LIGHT = QColor("#F6A142")
_BODY_DARK = QColor("#F65635")
_GRIP = QColor("#2B2B31")
_OUTLINE = QColor(20, 20, 24, 150)


def paint_highlighter(painter: QPainter, tip: QPointF, length: float, opacity: float = 1.0) -> None:
    """Draw the highlighter with its ink tip at ``tip``; ``length`` is tip-to-cap."""
    if length <= 0 or opacity <= 0:
        return
    painter.save()
    painter.setOpacity(painter.opacity() * opacity)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(tip)
    painter.rotate(ANGLE_DEGREES)
    painter.scale(length, length)
    pen = painter.pen()
    pen.setColor(_OUTLINE)
    pen.setWidthF(0.006)
    painter.setPen(pen)

    # Soft shadow under the pen, offset down-right, so it reads as lifted off the slide.
    shadow = QPainterPath()
    shadow.addRoundedRect(QRectF(0.16, -0.085, 0.82, 0.17), 0.05, 0.05)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.translate(0.01, 0.025)
    painter.fillPath(shadow, QColor(0, 0, 0, 28))
    painter.restore()

    # Chisel nib: a slanted felt wedge, saturated with ink.
    nib = QPolygonF(
        [QPointF(0.0, -0.03), QPointF(0.12, -0.065), QPointF(0.12, 0.065), QPointF(0.035, 0.045)]
    )
    painter.setBrush(_INK)
    painter.drawPolygon(nib)

    # Grip collar between nib and barrel.
    painter.setBrush(_GRIP)
    painter.drawRoundedRect(QRectF(0.115, -0.075, 0.07, 0.15), 0.012, 0.012)

    # Barrel: Buddy's warm ramp, with a light stripe for a rounded, plastic look.
    barrel = QRectF(0.18, -0.085, 0.68, 0.17)
    gradient = QLinearGradient(QPointF(0, -0.085), QPointF(0, 0.085))
    gradient.setColorAt(0.0, _BODY_LIGHT)
    gradient.setColorAt(0.55, _INK)
    gradient.setColorAt(1.0, _BODY_DARK)
    painter.setBrush(gradient)
    painter.drawRoundedRect(barrel, 0.025, 0.025)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 70))
    painter.drawRoundedRect(QRectF(0.22, -0.062, 0.6, 0.028), 0.014, 0.014)

    # End cap.
    painter.setPen(pen)
    painter.setBrush(_GRIP)
    painter.drawRoundedRect(QRectF(0.85, -0.085, 0.12, 0.17), 0.03, 0.03)
    painter.restore()


# Rendered pen image for PowerPoint: the ink tip sits at this fraction of the image.
_IMAGE_SIZE = 512
TIP_FRACTION = (0.08, 0.92)
_cached: Path | None = None


def highlighter_png() -> Path:
    """A transparent PNG of the same pen, rendered once per run (safe off the GUI thread)."""
    global _cached
    if _cached is not None and _cached.exists():
        return _cached
    image = QImage(_IMAGE_SIZE, _IMAGE_SIZE, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    tip = QPointF(_IMAGE_SIZE * TIP_FRACTION[0], _IMAGE_SIZE * TIP_FRACTION[1])
    paint_highlighter(painter, tip, _IMAGE_SIZE * 1.05)
    painter.end()
    path = Path(tempfile.gettempdir()) / "buddy-highlighter-pen.png"
    if not image.save(str(path), "PNG"):
        raise OSError("Could not render the highlighter image.")
    _cached = path
    return path
