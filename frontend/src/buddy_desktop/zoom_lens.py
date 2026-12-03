"""Buddy's magnifying glass for zoom (#270): one Qt drawing shared by both presenting modes.

PDF mode paints it onto the slide surface; PowerPoint mode places a full-slide PNG rendered
from the same drawing, so the glass looks identical in both. The glass rings the zoom target,
the rest of the slide dims slightly, and a Buddy-orange handle points down and to the right.
"""

import math
import tempfile
import uuid
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from buddy_desktop.action_motion import PEN_RGB

_RIM = QColor("#141414")
_ACCENT = QColor(*PEN_RGB)
_HANDLE_LIGHT = QColor("#FF9852")
_HANDLE_DARK = QColor("#DE6F2B")
DIM_ALPHA = 0.32


def paint_magnifier(
    painter: QPainter,
    slide_width: float,
    slide_height: float,
    circle: tuple[float, float, float],
    opacity: float = 1.0,
) -> None:
    """Draw the glass in slide coordinates; the painter is already mapped to the slide."""
    if opacity <= 0:
        return
    cx, cy, radius = circle
    painter.save()
    painter.setOpacity(painter.opacity() * opacity)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Dim everything outside the glass so the eye goes to the target.
    outside = QPainterPath()
    outside.addRect(QRectF(0, 0, slide_width, slide_height))
    hole = QPainterPath()
    hole.addEllipse(QPointF(cx, cy), radius, radius)
    painter.fillPath(outside.subtracted(hole), QColor(0, 0, 0, round(255 * DIM_ALPHA)))

    # Handle: down-right at 45 degrees, a dark collar then an orange grip with a dark cap.
    angle = math.radians(45)
    painter.save()
    painter.translate(cx + math.cos(angle) * radius, cy + math.sin(angle) * radius)
    painter.rotate(45)
    thickness = radius * 0.2
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_RIM)
    painter.drawRoundedRect(QRectF(0, -thickness * 0.42, radius * 0.18, thickness * 0.84), 3, 3)
    grip = QLinearGradient(QPointF(0, -thickness / 2), QPointF(0, thickness / 2))
    grip.setColorAt(0.0, _HANDLE_LIGHT)
    grip.setColorAt(0.55, _ACCENT)
    grip.setColorAt(1.0, _HANDLE_DARK)
    painter.setBrush(grip)
    rounding = thickness * 0.3
    painter.drawRoundedRect(
        QRectF(radius * 0.16, -thickness / 2, radius * 0.62, thickness), rounding, rounding
    )
    painter.setBrush(_RIM)
    painter.drawRoundedRect(
        QRectF(radius * 0.74, -thickness / 2, radius * 0.16, thickness), rounding, rounding
    )
    painter.restore()

    # Glass: a faint sheen and a glint at the top left.
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 22))
    painter.drawEllipse(QPointF(cx, cy), radius, radius)
    glint = QPen(QColor(255, 255, 255, 150), radius * 0.045)
    glint.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(glint)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    inner = radius * 0.78
    painter.drawArc(QRectF(cx - inner, cy - inner, inner * 2, inner * 2), 105 * 16, 45 * 16)

    # Rim: a dark frame with a thin Buddy-orange inner ring.
    painter.setPen(QPen(_RIM, radius * 0.09))
    painter.drawEllipse(QPointF(cx, cy), radius, radius)
    painter.setPen(QPen(_ACCENT, radius * 0.025))
    painter.drawEllipse(QPointF(cx, cy), radius * 0.955, radius * 0.955)
    painter.restore()


def magnifier_png(
    slide_width: float, slide_height: float, circle: tuple[float, float, float], pixels: int
) -> Path:
    """A transparent full-slide PNG of the glass, for PowerPoint (safe off the GUI thread)."""
    scale = pixels / slide_width
    image = QImage(pixels, round(slide_height * scale), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.scale(scale, scale)
    paint_magnifier(painter, slide_width, slide_height, circle)
    painter.end()
    path = Path(tempfile.gettempdir()) / f"buddy-magnifier-{uuid.uuid4().hex}.png"
    if not image.save(str(path)):  # PNG, from the file extension.
        raise OSError("Could not render the magnifier image.")
    return path
