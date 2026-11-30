"""Shared timing and geometry for animated slide actions (#270).

Only how an action is shown changes here: the final region of every action is exactly the
region Buddy decided on. Both presenting modes use this module, so the PDF surface and the
PowerPoint slideshow draw the same pen stroke with the same timing.
"""

import math
from dataclasses import dataclass

from buddy_desktop.slide_contract import Region

# A marker sweep reads as "drawn" at roughly 0.4 s; longer starts to feel slow next to speech.
PEN_DURATION_MS = 420
# After the last stroke, the pen lifts away (fades) over this long.
PEN_LIFT_MS = 200
PEN_TOTAL_MS = PEN_DURATION_MS + PEN_LIFT_MS
# Pen length (tip to cap) as a multiple of the line height it is marking.
PEN_LENGTH_LINES = 3.4
# Fraction of the slide height treated as one line of body text when lines are unknown.
_LINE_FRACTION = 0.055
MAX_PEN_LINES = 6
# Buddy orange (#F5843D, the middle of the brand's warm ramp), identical in both modes.
PEN_RGB = (245, 132, 61)
# How strongly the ink covers the slide. Over a white slide both modes give the same tint:
# PDF multiplies at this opacity, PowerPoint uses (1 - PEN_OPACITY) shape transparency.
PEN_OPACITY = 0.55


def ease_out(t: float) -> float:
    """Critically damped feel: fast start, no overshoot, gentle settle."""
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


@dataclass(frozen=True)
class PenBand:
    """One marker stroke: drawn left to right during [start, end] of the animation."""

    region: Region
    start: float
    end: float

    def progress(self, t: float) -> float:
        if t >= self.end:
            return 1.0
        if t <= self.start:
            return 0.0
        return ease_out((t - self.start) / (self.end - self.start))


def _stagger(regions: list[Region]) -> tuple[PenBand, ...]:
    count = len(regions)
    return tuple(
        PenBand(region, index / count, (index + 1) / count) for index, region in enumerate(regions)
    )


def pen_bands(region: Region, slide_height: float) -> tuple[PenBand, ...]:
    """Split a highlight into one stroke per estimated text line, top to bottom."""
    line = max(1.0, slide_height * _LINE_FRACTION)
    count = 1 if region.height < line * 1.3 else round(region.height / line)
    count = max(1, min(MAX_PEN_LINES, count))
    height = region.height / count
    return _stagger(
        [
            Region(region.x, region.y + index * height, region.width, height)
            for index in range(count)
        ]
    )


def trimmed(band: PenBand, left: float, right: float) -> PenBand:
    """The same stroke, shortened to where this line's text actually starts and ends."""
    region = band.region
    left, right = max(region.x, left), min(region.x + region.width, right)
    if right - left < region.height:  # No readable ink found: keep the full stroke.
        return band
    return PenBand(Region(left, region.y, right - left, region.height), band.start, band.end)


def line_bands(lines: list[Region]) -> tuple[PenBand, ...]:
    """Strokes for measured text lines (PowerPoint knows each line's exact bounds)."""
    usable = [line for line in lines if line.width > 0 and line.height > 0][:MAX_PEN_LINES]
    return _stagger(usable)


def stroke_outline(band: Region, progress: float, seed: int) -> list[tuple[float, float]]:
    """A marker-shaped polygon: slanted nib ends and slightly uneven edges.

    The stroke stays inside ``band`` so the highlighted area never exceeds the decided
    region. ``seed`` makes the wobble stable for a given highlight (no flicker per frame).
    """
    width = band.width * min(1.0, max(0.0, progress))
    if width <= 0:
        return []
    inset = band.height * 0.08
    top, bottom = band.y + inset, band.y + band.height - inset
    slant = min(band.height * 0.25, width / 2)
    steps = max(2, min(24, int(width / max(1.0, band.height * 0.6))))
    wobble = band.height * 0.045
    top_edge, bottom_edge = [], []
    for index in range(steps + 1):
        x = band.x + slant + (width - 2 * slant) * index / steps
        phase = seed * 0.37 + index * 1.7
        top_edge.append((x, top + wobble * (0.5 + 0.5 * math.sin(phase))))
        bottom_edge.append((x - slant * 0.6, bottom - wobble * (0.5 + 0.5 * math.cos(phase))))
    return top_edge + list(reversed(bottom_edge))


def seed_for(region: Region) -> int:
    return int(region.x * 31 + region.y * 17 + region.width * 7 + region.height) % 997


def pen_tip(bands: tuple[PenBand, ...], t: float) -> tuple[float, float, float] | None:
    """Where the pen's ink tip is at stroke time ``t``: (x, y, line height), or None.

    The tip rides the leading edge of the stroke being drawn, at the lower part of the line
    as a hand-held highlighter would. Between lines it jumps to the next line's start.
    """
    if not bands:
        return None
    active = next((band for band in bands if t < band.end), bands[-1])
    region = active.region
    x = region.x + region.width * active.progress(t)
    return x, region.y + region.height * 0.72, region.height


def pen_lift(elapsed_ms: float) -> tuple[float, float]:
    """(stroke progress 0..1, pen opacity 0..1) at ``elapsed_ms`` since the stroke began."""
    stroke = min(1.0, max(0.0, elapsed_ms / PEN_DURATION_MS))
    if elapsed_ms <= PEN_DURATION_MS:
        return stroke, 1.0
    return stroke, max(0.0, 1 - (elapsed_ms - PEN_DURATION_MS) / PEN_LIFT_MS)
