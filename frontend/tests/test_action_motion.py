"""Animated highlight and zoom (#270): same final state, interruptible, opt-in per surface."""

from PySide6.QtGui import QColor, QImage

from buddy_desktop.action_motion import (
    PenBand,
    ease_out,
    seed_for,
    stroke_outline,
)
from buddy_desktop.slide_contract import Region


def test_easing_is_bounded_and_monotonic():
    values = [ease_out(step / 20) for step in range(-2, 23)]
    assert values[0] == 0.0 and values[-1] == 1.0
    assert all(a <= b for a, b in zip(values, values[1:], strict=False))


def test_strokes_never_leave_the_decided_region():
    region = Region(40, 60, 250, 90)
    seed = seed_for(region)
    for band in (PenBand(region, 0.0, 1.0),):
        for progress in (0.01, 0.4, 1.0):
            for x, y in stroke_outline(band.region, progress, seed):
                assert region.x <= x <= region.x + region.width
                assert region.y <= y <= region.y + region.height
    assert stroke_outline(Region(0, 0, 100, 20), 0.0, 1) == []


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


def test_a_busy_powerpoint_only_delays_the_final_stroke(monkeypatch):
    import pytest

    from buddy_desktop.powerpoint import PowerPointAutomation, PowerPointError

    monkeypatch.setattr("time.sleep", lambda _s: None)

    class Busy:
        def __init__(self, refusals):
            self.refusals, self.final = refusals, None

        def __setattr__(self, name, value):
            if name == "Width" and self.refusals > 0:
                object.__setattr__(self, "refusals", self.refusals - 1)
                raise RuntimeError("Call was rejected by callee.")
            object.__setattr__(self, name, value)

    shape = Busy(3)
    PowerPointAutomation._settle_strokes([(shape, 120.0)])
    assert shape.Width == 120.0 and shape.Visible == -1
    with pytest.raises(PowerPointError, match="stayed busy"):
        PowerPointAutomation._settle_strokes([(Busy(99), 120.0)])


def test_zoom_rests_on_the_glass_then_eases_in_and_the_glass_leaves_early():
    from buddy_desktop.action_motion import (
        LENS_HOLD_MS,
        ZOOM_MS,
        lens_circle,
        zoom_frame,
        zoom_total_ms,
    )

    assert zoom_frame(0, True).camera == 0 and zoom_frame(LENS_HOLD_MS - 1, True).lens == 1.0
    middle = zoom_frame(LENS_HOLD_MS + ZOOM_MS / 2, True)
    assert 0.4 < middle.camera < 0.6 and middle.lens == 0.0
    assert zoom_frame(zoom_total_ms(True), True).camera == 1.0
    assert zoom_frame(0, False).lens == 0.0 and zoom_frame(zoom_total_ms(False), False).camera == 1
    cx, cy, r = lens_circle(Region(100, 100, 40, 30), 960, 540)
    assert (cx, cy) == (120, 115) and r > 25  # Small targets are enclosed.
    assert lens_circle(Region(0, 100, 900, 40), 960, 540)[2] <= 0.24 * 540  # Wide: capped.


def test_presenting_zoom_moves_the_view_while_region_is_the_target_at_once(qtbot):
    surface = _surface(qtbot)
    surface.animate_zoom = True
    target = Region(100, 50, 100, 60)
    surface.set_region(target)
    assert surface.region == target  # Decision state never waits for the animation.
    assert surface._display is not None and surface._lens is not None
    qtbot.waitUntil(lambda: surface._display is None, timeout=3000)
    assert surface.mapping() is not None
    surface.reset()
    assert surface.region == surface.slide.full
    assert surface._lens is None and surface._display is not None  # Out: smooth, no glass.
    surface.set_region(target)
    surface.commit(surface.slide, QImage(400, 225, QImage.Format.Format_ARGB32), target)
    assert surface._display is None  # A new slide ends any camera move at once.


def test_validation_surfaces_still_jump_straight_to_the_region(qtbot):
    surface = _surface(qtbot)
    surface.set_region(Region(100, 50, 100, 60))
    assert surface._display is None and surface._lens is None


def test_a_removed_or_replaced_highlight_fades_away(qtbot):
    surface = _surface(qtbot)
    surface.pen_highlights = True
    first = Region(10, 10, 200, 20)
    surface.set_highlight(first)
    qtbot.waitUntil(lambda: surface._pen_progress == 1.0, timeout=2000)
    surface.reset()
    assert surface.highlight is None  # Gone from Buddy's state at once...
    assert surface._fading and surface._fade_opacity == 1.0  # ...while it fades on screen.
    surface.grab()
    qtbot.waitUntil(lambda: not surface._fading, timeout=2000)
    surface.set_highlight(first)
    surface.set_highlight(Region(10, 60, 200, 20))
    assert surface._fading  # The old one fades while the new one draws.
    surface.commit(surface.slide, QImage(400, 225, QImage.Format.Format_ARGB32), surface.slide.full)
    assert not surface._fading  # A new slide replaces everything at once.


def test_powerpoint_annotations_fade_before_they_are_deleted(monkeypatch):
    from types import SimpleNamespace

    from buddy_desktop.powerpoint import PowerPointAutomation

    monkeypatch.setattr("time.sleep", lambda _s: None)
    fill = SimpleNamespace(Visible=-1, Transparency=0.45)
    line = SimpleNamespace(Visible=0, Transparency=0.0)
    history = []

    class Fill(SimpleNamespace):
        def __setattr__(self, name, value):
            if name == "Transparency":
                history.append(value)
            super().__setattr__(name, value)

    fill = Fill(Visible=-1, Transparency=0.45)
    PowerPointAutomation._fade_out([SimpleNamespace(Fill=fill, Line=line)])
    assert history == sorted(history) and history[-1] == 1.0
    assert line.Transparency == 0.0  # Hidden outlines are left alone.
    PowerPointAutomation._fade_out([SimpleNamespace()])  # Shapes without formats are skipped.


def test_a_tall_highlight_is_one_stroke(qtbot):
    surface = _surface(qtbot)
    surface.pen_highlights = True
    surface.set_highlight(Region(10, 10, 300, 120))  # Several lines tall.
    assert len(surface._pen_bands) == 1
