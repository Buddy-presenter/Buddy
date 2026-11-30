import contextlib
import time
from types import SimpleNamespace

from buddy_desktop.powerpoint_direct_zoom import MagnifierSession, ZoomPlan


class FakeMagnifier:
    def __init__(self):
        self.current = ZoomPlan(1, 0, 0)
        self.calls = []

    def MagInitialize(self):
        return 1

    def MagUninitialize(self):
        return 1

    def MagGetFullscreenTransform(self, scale, x, y):
        scale._obj.value, x._obj.value, y._obj.value = (
            self.current.scale,
            self.current.x,
            self.current.y,
        )
        return 1

    def MagSetFullscreenTransform(self, scale, x, y):
        self.current = ZoomPlan(scale.value, x, y)
        self.calls.append(self.current)
        return 1


def test_one_direct_transform_and_reset():
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)
    session.apply(42, ZoomPlan(2, 100, 200))
    assert lib.calls == [ZoomPlan(2, 100, 200)]
    session.release()
    assert lib.calls == [ZoomPlan(2, 100, 200), ZoomPlan(1, 0, 0)]


def test_focus_loss_restores_and_foreign_transform_is_not_overwritten():
    lib = FakeMagnifier()
    focus = {"hwnd": 42}
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: focus["hwnd"])
    session = MagnifierSession(gui, lib)
    session.apply(42, ZoomPlan(2, 100, 200))
    focus["hwnd"] = 43
    deadline = time.monotonic() + 2
    while session.owned and time.monotonic() < deadline:
        time.sleep(0.02)
    assert lib.current == ZoomPlan(1, 0, 0)
    focus["hwnd"] = 42
    session.apply(42, ZoomPlan(2, 100, 200))
    lib.current = ZoomPlan(3, 20, 30)
    session.release()
    assert lib.current == ZoomPlan(3, 20, 30)


def test_zoom_glides_in_and_out_in_single_transform_steps(monkeypatch):
    """#270: every step sets scale and position in one call, and the view only grows."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)
    steps = []
    session.apply(42, ZoomPlan(2, 480, 270), (1920, 1080), steps.append)
    assert len(lib.calls) > 10 and lib.calls[-1] == ZoomPlan(2, 480, 270)
    scales = [plan.scale for plan in lib.calls]
    assert scales == sorted(scales) and 1 < scales[0] < 2
    assert steps[-1] == 1.0 and steps == sorted(steps)
    for plan in lib.calls:  # The visible area never leaves the screen.
        assert 0 <= plan.x <= 1920 - 1920 / plan.scale + 1
    lib.calls.clear()
    session.release(animate=True)
    assert len(lib.calls) > 10 and lib.calls[-1] == ZoomPlan(1, 0, 0)
    scales = [plan.scale for plan in lib.calls]
    assert scales == sorted(scales, reverse=True)


def test_an_interrupted_glide_is_always_reset(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)

    def fail(progress):
        if progress > 0.5:
            raise KeyboardInterrupt  # Not swallowed: simulates the glide being cut short.

    with contextlib.suppress(KeyboardInterrupt):
        session.apply(42, ZoomPlan(3, 600, 300), (1920, 1080), fail)
    assert lib.current == ZoomPlan(1, 0, 0) and session.owned is None


def test_release_still_resets_when_windows_cannot_read_the_view(monkeypatch):
    """The slideshow closing mid-zoom must not leave the screen magnified or crash."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)
    session.apply(42, ZoomPlan(2, 100, 200))
    lib.MagGetFullscreenTransform = lambda *_a: 0  # Windows can no longer report the view.
    session.release(animate=True)
    assert lib.current == ZoomPlan(1, 0, 0) and session.owned is None


def test_zoom_out_reports_progress_so_the_glass_can_gather(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)
    session.apply(42, ZoomPlan(2, 480, 270), (1920, 1080))
    steps = []
    session.release(animate=True, on_step=steps.append)
    assert steps and steps == sorted(steps) and lib.current == ZoomPlan(1, 0, 0)


def test_a_new_zoom_glides_on_from_the_current_one(monkeypatch):
    """#270: as in PDF mode, zooming while zoomed never snaps back to the full slide."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    lib = FakeMagnifier()
    gui = SimpleNamespace(IsWindow=lambda _: True, GetForegroundWindow=lambda: 42)
    session = MagnifierSession(gui, lib)
    session.apply(42, ZoomPlan(2, 480, 270), (1920, 1080))
    lib.calls.clear()
    session.apply(42, ZoomPlan(3, 640, 360), (1920, 1080))
    assert ZoomPlan(1, 0, 0) not in lib.calls  # Never back to the full slide in between.
    assert min(plan.scale for plan in lib.calls) >= 2 and lib.current == ZoomPlan(3, 640, 360)
