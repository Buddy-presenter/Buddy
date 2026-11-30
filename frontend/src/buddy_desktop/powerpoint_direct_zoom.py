"""Direct, owned Windows fullscreen magnification for a PowerPoint slideshow."""

from __future__ import annotations

import contextlib
import ctypes
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

from buddy_desktop.powerpoint_contract import PowerPointError, PresentationInfo
from buddy_desktop.slide_contract import Region


@dataclass(frozen=True)
class ZoomPlan:
    scale: float
    x: int
    y: int


def direct_zoom_plan(
    info: PresentationInfo,
    region: Region,
    client: tuple[int, int, int, int],
    screen: tuple[int, int],
) -> ZoomPlan:
    """Fit a slide region into a single primary display, with a visible margin."""
    left, top, right, bottom = client
    width, height = screen
    if client != (0, 0, width, height) or min(width, height) <= 0:
        raise PowerPointError("Direct zoom requires a fullscreen slideshow on the primary display.")
    if min(info.slide_width, info.slide_height, region.width, region.height) <= 0:
        raise PowerPointError("The PowerPoint zoom region is invalid.")
    slide_scale = min((right - left) / info.slide_width, (bottom - top) / info.slide_height)
    slide_x = left + ((right - left) - info.slide_width * slide_scale) / 2
    slide_y = top + ((bottom - top) - info.slide_height * slide_scale) / 2
    cx = slide_x + (region.x + region.width / 2) * slide_scale
    cy = slide_y + (region.y + region.height / 2) * slide_scale
    scale = min(
        4.0,
        0.94 * width / (region.width * slide_scale),
        0.94 * height / (region.height * slide_scale),
    )
    if not all(math.isfinite(value) for value in (cx, cy, scale)) or scale <= 1.01:
        raise PowerPointError("This region is too large to fit at a magnified level.")
    x = max(0, min(round(width - width / scale), round(cx - width / (2 * scale))))
    y = max(0, min(round(height - height / scale), round(cy - height / (2 * scale))))
    return ZoomPlan(scale, x, y)


class MagnifierSession:
    """Own only our transform; release it on focus loss, reset or process exit."""

    def __init__(self, gui: Any, library: Any | None = None) -> None:
        self.gui = gui
        self.mag = library or getattr(ctypes, "WinDLL")("Magnification.dll", use_last_error=True)  # noqa: B009
        if library is None:
            self.mag.MagInitialize.restype = ctypes.c_int
            self.mag.MagUninitialize.restype = ctypes.c_int
            self.mag.MagSetFullscreenTransform.argtypes = [
                ctypes.c_float,
                ctypes.c_int,
                ctypes.c_int,
            ]
            self.mag.MagSetFullscreenTransform.restype = ctypes.c_int
            self.mag.MagGetFullscreenTransform.argtypes = [
                ctypes.POINTER(ctypes.c_float),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
            ]
            self.mag.MagGetFullscreenTransform.restype = ctypes.c_int
        self.lock = threading.RLock()
        self.owned: ZoomPlan | None = None
        self.screen: tuple[int, int] | None = None
        self.gliding = False  # A glide step is ours even before it matches the final plan.
        self.initialized = False
        self.generation = 0

    def _get(self) -> ZoomPlan:
        scale, x, y = ctypes.c_float(), ctypes.c_int(), ctypes.c_int()
        if not self.mag.MagGetFullscreenTransform(
            ctypes.byref(scale), ctypes.byref(x), ctypes.byref(y)
        ):
            raise PowerPointError("Windows could not read the current magnification.")
        return ZoomPlan(scale.value, x.value, y.value)

    def _set(self, plan: ZoomPlan) -> None:
        if not self.mag.MagSetFullscreenTransform(ctypes.c_float(plan.scale), plan.x, plan.y):
            raise PowerPointError("Windows could not set the slideshow magnification.")

    @staticmethod
    def _matches(first: ZoomPlan, second: ZoomPlan) -> bool:
        return (
            abs(first.scale - second.scale) < 0.001 and first.x == second.x and first.y == second.y
        )

    def _glide(self, start: ZoomPlan, end: ZoomPlan, duration_ms: int, on_step: Any = None) -> None:
        """Ease the magnifier between two views (#270).

        Each step is one MagSetFullscreenTransform call that sets scale and position
        together, so the slide never shivers between a half-applied scale and offset. The
        visible rectangle is interpolated, keeping the target steady as it grows.
        """
        from buddy_desktop.action_motion import ZOOM_FRAMES, ease_in_out

        if self.screen is None or duration_ms <= 0:
            return
        width, height = self.screen
        a = (start.x, start.y, width / start.scale, height / start.scale)
        b = (end.x, end.y, width / end.scale, height / end.scale)
        for frame in range(1, ZOOM_FRAMES):
            t = ease_in_out(frame / ZOOM_FRAMES)
            x, y, w, _h = (p + (q - p) * t for p, q in zip(a, b, strict=True))
            scale = width / w
            self._set(
                ZoomPlan(
                    scale,
                    max(0, min(round(width - width / scale), round(x))),
                    max(0, min(round(height - height / scale), round(y))),
                )
            )
            if on_step is not None:
                with contextlib.suppress(Exception):
                    on_step(frame / ZOOM_FRAMES)
            time.sleep(duration_ms / 1000 / ZOOM_FRAMES)

    def release(self, *, animate: bool = False, on_step: Any = None) -> None:
        with self.lock:
            self.generation += 1
            try:
                try:
                    ours = self.owned is not None and (
                        self.gliding or self._matches(self._get(), self.owned)
                    )
                except PowerPointError:
                    # Windows cannot report the view (the slideshow may have just closed). We
                    # still own a transform, so return the screen to normal rather than risk
                    # leaving it magnified.
                    ours, animate = self.owned is not None, False
                owned = self.owned
                if ours and owned is not None:
                    if animate:
                        from buddy_desktop.action_motion import ZOOM_OUT_MS

                        with contextlib.suppress(PowerPointError):
                            self._glide(owned, ZoomPlan(1.0, 0, 0), ZOOM_OUT_MS, on_step)
                    with contextlib.suppress(PowerPointError):
                        self._set(ZoomPlan(1.0, 0, 0))
            finally:
                self.owned = None
                self.gliding = False
                if self.initialized:
                    self.mag.MagUninitialize()
                    self.initialized = False

    def apply(
        self,
        hwnd: int,
        plan: ZoomPlan,
        screen: tuple[int, int] | None = None,
        on_step: Any = None,
    ) -> None:
        with self.lock:
            start = ZoomPlan(1.0, 0, 0)
            current = self.owned
            try:
                ours = (
                    current is not None
                    and self.initialized
                    and self._matches(self._get(), current)
                    and screen is not None
                    and screen == self.screen
                )
            except PowerPointError:
                ours = False
            if ours and current is not None:
                start = current  # Glide on from our own zoom, as PDF mode does.
                self.generation += 1  # Retire the previous zoom's focus watcher.
            else:
                self.release()
                if not self.mag.MagInitialize():
                    raise PowerPointError("Windows magnification is unavailable.")
                self.initialized = True
            try:
                if not ours:
                    existing = self._get()
                    if abs(existing.scale - 1.0) > 0.001:
                        raise PowerPointError(
                            "Another screen magnifier is active. Close it before zooming."
                        )
                self.screen = screen
                if screen is not None:
                    from buddy_desktop.action_motion import ZOOM_MS

                    self.owned = plan  # Owned from the first step, so cleanup always resets.
                    self.gliding = True
                    try:
                        self._glide(start, plan, ZOOM_MS, on_step)
                    finally:
                        if on_step is not None:
                            with contextlib.suppress(Exception):
                                on_step(1.0)
                self._set(plan)
                self.owned = plan
                self.gliding = False  # Only after the final view is set (see release).
                if not self._matches(self._get(), plan):
                    raise PowerPointError("Windows did not confirm the requested magnification.")
                self.generation += 1
                generation = self.generation
            except BaseException:  # Even an interrupted glide must not leave the screen zoomed.
                self.release()
                raise

        def watch() -> None:
            while True:
                threading.Event().wait(0.15)
                with self.lock:
                    if self.generation != generation or self.owned is None:
                        return
                    if not self.gui.IsWindow(hwnd) or self.gui.GetForegroundWindow() != hwnd:
                        with contextlib.suppress(Exception):  # Background clean-up never crashes.
                            self.release()
                        return

        threading.Thread(target=watch, name="buddy-zoom-cleanup", daemon=True).start()
