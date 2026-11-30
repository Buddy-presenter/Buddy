"""Animated pen highlight (#270): same final region, interruptible, opt-in per surface."""

from PySide6.QtGui import QColor, QImage

from buddy_desktop.action_motion import (
    ease_out,
    line_bands,
    pen_bands,
    seed_for,
    stroke_outline,
)
from buddy_desktop.slide_contract import Region


def test_easing_is_bounded_and_monotonic():
    values = [ease_out(step / 20) for step in range(-2, 23)]
    assert values[0] == 0.0 and values[-1] == 1.0
    assert all(a <= b for a, b in zip(values, values[1:], strict=False))


def test_one_line_highlight_is_one_stroke_and_strokes_are_staggered():
    assert len(pen_bands(Region(10, 10, 300, 20), 400)) == 1
    bands = pen_bands(Region(10, 10, 300, 112), 520)  # About four 28-unit lines.
    assert len(bands) == 4
    assert bands[0].start == 0 and bands[-1].end == 1
    assert bands[1].progress(0.2) == 0 and bands[0].progress(0.3) == 1
    assert sum(band.region.height for band in bands) == 112


def test_strokes_never_leave_the_decided_region():
    region = Region(40, 60, 250, 90)
    seed = seed_for(region)
    for band in pen_bands(region, 400):
        for progress in (0.01, 0.4, 1.0):
            for x, y in stroke_outline(band.region, progress, seed):
                assert region.x <= x <= region.x + region.width
                assert region.y <= y <= region.y + region.height
    assert stroke_outline(Region(0, 0, 100, 20), 0.0, 1) == []


def test_measured_lines_skip_empty_lines_and_cap_the_count():
    lines = [Region(0, i * 20, 100, 18) for i in range(9)] + [Region(0, 0, 0, 10)]
    assert len(line_bands(lines)) == 6


def _surface(qtbot):
    from buddy_desktop.slide_contract import Slide
    from buddy_desktop.slide_surface import SlideSurface

    surface = SlideSurface()
    qtbot.addWidget(surface)
    surface.resize(400, 225)
    image = QImage(400, 225, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    slide = Slide("s1", 400, 225, "s1.png", 400, 225, "0" * 64)
    surface.commit(slide, image, slide.full)
    return surface


def test_surfaces_keep_the_classic_box_unless_presenting(qtbot):
    surface = _surface(qtbot)
    surface.set_highlight(Region(10, 10, 100, 20))
    assert surface.pen_highlights is False and surface._pen_progress == 1.0


def test_pen_animates_then_rests_and_any_new_action_finishes_it(qtbot):
    surface = _surface(qtbot)
    surface.pen_highlights = True
    region = Region(10, 10, 200, 20)
    surface.set_highlight(region)
    assert surface._pen_progress < 1.0
    qtbot.waitUntil(lambda: surface._pen_progress == 1.0, timeout=2000)
    assert surface.highlight == region

    surface.set_highlight(region)
    assert surface._pen_progress < 1.0
    surface.reset()  # Interrupt mid-stroke.
    assert surface._pen_progress == 1.0 and surface.highlight is None
