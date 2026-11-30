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
# A removed highlight fades away over this long (#270).
HIGHLIGHT_FADE_MS = 220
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


def trimmed(band: PenBand, left: float, right: float) -> PenBand:
    """The same stroke, shortened to where this line's text actually starts and ends."""
    region = band.region
    left, right = max(region.x, left), min(region.x + region.width, right)
    if right - left < region.height:  # No readable ink found: keep the full stroke.
        return band
    return PenBand(Region(left, region.y, right - left, region.height), band.start, band.end)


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


# Zoom (#270): a magnifying glass marks the target, then the view eases into it.
LENS_IN_MS = 120  # Glass fades in (PDF; PowerPoint shows it at once).
LENS_HOLD_MS = 320  # Glass rests on the target before the zoom starts (includes fade-in).
ZOOM_MS = 560  # Smooth zoom into the region.
ZOOM_OUT_MS = ZOOM_MS  # Zoom out mirrors zoom in.
LENS_FADE_FRACTION = 0.4  # The glass is gone by this fraction of the zoom.
ZOOM_FRAMES = 24  # PowerPoint magnifier steps for a zoom (one atomic call each).


def lerp_region(start: Region, end: Region, t: float) -> Region:
    return Region(
        start.x + (end.x - start.x) * t,
        start.y + (end.y - start.y) * t,
        start.width + (end.width - start.width) * t,
        start.height + (end.height - start.height) * t,
    )


def lens_circle(
    region: Region, slide_width: float, slide_height: float
) -> tuple[float, float, float]:
    """The glass hugs the target, but never grows past a hand-held size on the slide.

    Small targets are fully enclosed; a wide one (a whole text line) gets a glass centred
    on it that marks the spot rather than swallowing the slide.
    """
    radius = 0.5 * math.hypot(region.width, region.height) * 1.08
    radius = min(radius, 0.24 * min(slide_width, slide_height))
    return region.x + region.width / 2, region.y + region.height / 2, max(radius, 8.0)


@dataclass(frozen=True)
class ZoomFrame:
    camera: float  # 0..1 progress of the view from start to target (already eased)
    lens: float  # 0..1 glass opacity


def zoom_frame(elapsed_ms: float, with_lens: bool) -> ZoomFrame:
    """Camera progress and glass opacity ``elapsed_ms`` after a zoom action started.

    Zoom in: the glass rests on the target, then the view glides in while the glass leaves.
    Zoom out (no glass): just the smooth glide back.
    """
    if not with_lens:
        t = min(1.0, max(0.0, elapsed_ms / ZOOM_MS))
        return ZoomFrame(ease_in_out(t), 0.0)
    if elapsed_ms < LENS_HOLD_MS:
        return ZoomFrame(0.0, min(1.0, elapsed_ms / LENS_IN_MS))
    t = min(1.0, max(0.0, (elapsed_ms - LENS_HOLD_MS) / ZOOM_MS))
    return ZoomFrame(ease_in_out(t), max(0.0, 1 - t / LENS_FADE_FRACTION))


def zoom_total_ms(with_lens: bool) -> int:
    return LENS_HOLD_MS + ZOOM_MS if with_lens else ZOOM_MS


def ease_in_out(t: float) -> float:
    """Gentle start and settle for camera moves (no overshoot)."""
    t = min(1.0, max(0.0, t))
    return 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2
