"""Windows desktop PowerPoint launch and slideshow discovery.

All COM work is performed inside the calling background task. COM interfaces are never
shared with Qt widgets or retained between tasks; a connected slideshow is identified by
its canonical source path and is revalidated before Buddy reports it as connected.
"""

from __future__ import annotations

import contextlib
import importlib
import math
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

import psutil  # type: ignore[import-untyped]

from buddy_desktop.action_motion import LENS_HOLD_MS
from buddy_desktop.powerpoint_contract import (
    PowerPointAction,
    PowerPointActionResult,
    PowerPointFrame,
)
from buddy_desktop.powerpoint_contract import PowerPointError as PowerPointError
from buddy_desktop.powerpoint_contract import PresentationInfo as PresentationInfo
from buddy_desktop.powerpoint_contract import canonical_path as canonical_path
from buddy_desktop.slide_contract import Region


class PowerPointAutomation:
    """Small late-bound COM adapter; methods return plain data only."""

    def __init__(
        self,
        *,
        platform_name: str | None = None,
        com_loader: Callable[[], tuple[Any, Any]] | None = None,
        progid_probe: Callable[[], None] | None = None,
        process_probe: Callable[[], bool] | None = None,
        zoom_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._platform_name = platform_name or sys.platform
        self._com_loader = com_loader
        self._progid_probe = progid_probe
        self._process_probe = process_probe or self._powerpoint_process_running
        self._zoom_factory = zoom_factory
        self._zoom_window_id: int | None = None
        self._magnifier_session: Any | None = None
        # One PowerPointAutomation instance serves a single TaskRunner, so operations are
        # serialized. The slide names themselves survive a Buddy restart while the
        # read-only PowerPoint session remains open; Reset scans by this private prefix.
        self._annotation_groups: dict[tuple[str, int, int, float, float], list[list[str]]] = {}
        # Buddy's highlights per slide. Like PDF mode, they belong to the slide on screen and
        # are cleared when Buddy changes slide; presenter drawings are kept (#270).
        self._highlight_names: dict[tuple[str, int, int, float, float], list[str]] = {}
        self._zoom_region: Region | None = None
        self._zoom_slide_key: tuple[str, int, int, float, float] | None = None

    _MANAGED_ANNOTATION_PREFIX = "BuddyAnnotation_"

    @classmethod
    def _name_shape(cls, shape: Any) -> str:
        name = cls._MANAGED_ANNOTATION_PREFIX + uuid.uuid4().hex
        shape.Name = name
        return name

    @classmethod
    def _delete_named_shapes(cls, slide: Any, names: list[str], *, fade: bool = True) -> list[str]:
        """Delete named shapes and return names still present after attempted deletion."""
        shapes = slide.Shapes
        requested = set(names)
        found: dict[str, Any] = {}
        for index in range(shapes.Count, 0, -1):
            shape = shapes.Item(index)
            name = str(shape.Name)
            if name in requested:
                found[name] = shape

        if fade:
            cls._fade_out([found[name] for name in names if name in found])
        for name in reversed(names):
            shape = found.get(name)
            if shape is None:
                # A presenter may have removed this annotation directly in PowerPoint.
                continue
            with suppress(Exception):
                shape.Delete()
        remaining = {str(shapes.Item(index).Name) for index in range(1, shapes.Count + 1)}
        return [name for name in names if name in remaining]

    @staticmethod
    def _fade_out(shapes: list[Any]) -> None:
        """Fade Buddy's annotations away before deleting them (#270).

        Each step changes one transparency per shape, so nothing moves or shivers. A busy
        PowerPoint only skips a step; the caller deletes the shapes either way.
        """
        from buddy_desktop.action_motion import HIGHLIGHT_FADE_MS

        parts: list[tuple[Any, float]] = []
        for shape in shapes:
            for part in ("Fill", "Line"):
                with suppress(Exception):
                    fmt = getattr(shape, part)
                    if fmt.Visible:
                        parts.append((fmt, float(fmt.Transparency)))
        if not parts:
            return
        frames = 6
        for frame in range(1, frames + 1):
            for fmt, start in parts:
                with suppress(Exception):
                    fmt.Transparency = start + (1 - start) * frame / frames
            time.sleep(HIGHLIGHT_FADE_MS / 1000 / frames)

    @classmethod
    def _delete_all_managed_shapes(cls, slide: Any) -> list[str]:
        shapes = slide.Shapes
        names = []
        for index in range(shapes.Count, 0, -1):
            shape = shapes.Item(index)
            name = str(shape.Name)
            if name.startswith(cls._MANAGED_ANNOTATION_PREFIX):
                names.append(name)
        return cls._delete_named_shapes(slide, names)

    def _retain_annotation_groups(
        self, key: tuple[str, int, int, float, float], names: list[str]
    ) -> None:
        groups = self._annotation_groups.get(key)
        if groups is None:
            return
        remaining = set(names)
        groups[:] = [[name for name in group if name in remaining] for group in groups]
        groups[:] = [group for group in groups if group]

    def _delete_managed_shapes_in_region(
        self, slide: Any, key: tuple[str, int, int, float, float], region: Any
    ) -> None:
        shapes = slide.Shapes
        names = []
        left, top = region.x, region.y
        right, bottom = left + region.width, top + region.height
        for index in range(shapes.Count, 0, -1):
            shape = shapes.Item(index)
            name = str(shape.Name)
            if not name.startswith(self._MANAGED_ANNOTATION_PREFIX):
                continue
            shape_left, shape_top = float(shape.Left), float(shape.Top)
            shape_right = shape_left + float(shape.Width)
            shape_bottom = shape_top + float(shape.Height)
            if (
                shape_left <= right
                and shape_right >= left
                and shape_top <= bottom
                and shape_bottom >= top
            ):
                names.append(name)
        remaining = self._delete_named_shapes(slide, names)
        attempted = set(names)
        still_present = set(remaining) | {
            name
            for group in self._annotation_groups.get(key, [])
            for name in group
            if name not in attempted
        }
        self._retain_annotation_groups(key, list(still_present))
        if remaining:
            raise PowerPointError(
                "PowerPoint could not erase every Buddy annotation in the selected area. "
                "Remaining annotations are still tracked; retry the erase."
            )
        groups = self._annotation_groups.get(key)
        if groups is not None:
            removed = set(names)
            groups[:] = [[name for name in group if name not in removed] for group in groups]
            groups[:] = [group for group in groups if group]

    @classmethod
    def _configure_line(cls, shape: Any, color: int, *, arrow: bool = False) -> str:
        name = cls._name_shape(shape)
        shape.Line.ForeColor.RGB = color
        shape.Line.Weight = 2.25
        if arrow:
            shape.Line.EndArrowheadStyle = 2  # msoArrowheadTriangle
        return name

    @classmethod
    def _configure_box(
        cls,
        shape: Any,
        color: int,
        *,
        filled: bool,
        transparency: float,
    ) -> str:
        name = cls._name_shape(shape)
        shape.Fill.Solid()
        shape.Fill.ForeColor.RGB = color
        shape.Shadow.Visible = 0
        shape.Fill.Transparency = transparency if filled else 1
        if filled:
            shape.Line.Visible = 0
        else:
            shape.Line.ForeColor.RGB = color
            shape.Line.Weight = 2.25
        return name

    @classmethod
    def _source_shape(cls, shapes: Any, identifier: int) -> Any:
        pending = [shapes]
        visited = 0
        while pending:
            collection = pending.pop()
            for index in range(1, collection.Count + 1):
                visited += 1
                if visited > 25000:
                    raise PowerPointError("The slide exceeds the source object limit.")
                item = collection.Item(index)
                if int(getattr(item, "Id", -1)) == identifier:
                    return item
                if getattr(item, "Type", None) == 6:  # msoGroup
                    pending.append(item.GroupItems)
        raise PowerPointError("The source object is no longer available on this slide.")

    @classmethod
    def _draw_pen_highlight(
        cls,
        shapes: Any,
        action: PowerPointAction,
        region: Region,
        text_range: Any,
        validate_target: Callable[[], Any],
        created: list[Any],
    ) -> list[str]:
        """Sweep a marker stroke across each line, inside PowerPoint itself (#270).

        The strokes are ordinary slide shapes, so audiences see them even when only the
        PowerPoint window is shared. They grow left to right, then rest at the decided region.
        """
        import time

        from buddy_desktop.action_motion import (
            PEN_DURATION_MS,
            PEN_OPACITY,
            PEN_RGB,
            PenBand,
        )

        # One stroke per highlight, however tall: a highlight is a single mark.
        bands = (PenBand(region, 0.0, 1.0),)
        strokes: list[tuple[Any, float]] = []
        names: list[str] = []
        for band in bands:
            validate_target()
            area = band.region
            inset = area.height * 0.08
            shape = shapes.AddShape(5, area.x, area.y + inset, 1, area.height - 2 * inset)
            created.append(shape)
            with contextlib.suppress(Exception):
                shape.Adjustments.Item(1, 0.5)  # Rounded nib ends.
            red, green, blue = PEN_RGB
            names.append(
                cls._configure_box(  # PowerPoint colors are BGR integers.
                    shape, red | green << 8 | blue << 16, filled=True, transparency=1 - PEN_OPACITY
                )
            )
            strokes.append((shape, area.width))
            # Like real ink: the stroke sits just under the text it marks, above everything
            # else, so the words stay fully dark instead of being tinted.
            with contextlib.suppress(Exception):
                source = text_range.Parent.Parent
                while shape.ZOrderPosition > source.ZOrderPosition:
                    shape.ZOrder(3)  # msoSendBackward
        frames = 14
        for frame in range(1, frames + 1):
            moment = frame / frames
            for (shape, width), band in zip(strokes, bands, strict=True):
                progress = band.progress(moment)
                # A busy PowerPoint ("call rejected") only skips this frame of motion.
                with contextlib.suppress(Exception):
                    shape.Width = max(1.0, width * progress)
                    shape.Visible = -1 if progress > 0 else 0  # No sliver before its turn.
            time.sleep(PEN_DURATION_MS / 1000 / frames)
        cls._settle_strokes(strokes)
        return names

    @staticmethod
    def _settle_strokes(strokes: list[tuple[Any, float]]) -> None:
        """Every stroke must end at its full, visible size, even if PowerPoint was busy."""
        for shape, width in strokes:
            for attempt in range(20):
                try:
                    shape.Width = width
                    shape.Visible = -1
                    break
                except Exception:
                    if attempt == 19:
                        raise PowerPointError(
                            "PowerPoint stayed busy and the highlight could not finish."
                        ) from None
                    time.sleep(0.05)

    @classmethod
    def _create_annotation_shapes(
        cls,
        slide: Any,
        action: PowerPointAction,
        validate_target: Callable[[], Any],
    ) -> list[str]:
        """Create editable slide objects so Buddy can remove each annotation precisely."""
        shapes = slide.Shapes
        r = action.region
        points = action.points
        text_range: Any = None
        if action.source_shape_id is not None:
            source = cls._source_shape(shapes, action.source_shape_id)
            if r is None:
                r = Region(*map(float, (source.Left, source.Top, source.Width, source.Height)))
            if getattr(source, "HasTable", False) and action.target_text:
                from buddy_desktop.powerpoint_table import table_region

                r = table_region(source, action.target_text)
            elif source.HasTextFrame and source.TextFrame.HasText:
                if action.kind in {"draw_diamond", "draw_triangle", "draw_hexagon", "draw_star"}:
                    raise PowerPointError("This geometric outline cannot safely frame text.")
                tr = source.TextFrame.TextRange
                if action.target_text:
                    text = str(tr.Text).replace("\r", "\n").replace("\v", "\n")
                    if text.count(action.target_text) != 1:
                        raise PowerPointError("The selected source phrase is missing or ambiguous.")
                    text_start = text.index(action.target_text)
                    offset = len(text[:text_start].encode("utf-16-le")) // 2
                    length = len(action.target_text.encode("utf-16-le")) // 2
                    tr = tr.Characters(offset + 1, length)
                text_range = tr
                x, y, width, height = map(
                    float, (tr.BoundLeft, tr.BoundTop, tr.BoundWidth, tr.BoundHeight)
                )
                if not all(math.isfinite(v) for v in (x, y, width, height)):
                    raise PowerPointError("PowerPoint could not measure the selected text.")
                right = min(action.target.slide_width, x + width + 3)
                bottom = min(action.target.slide_height, y + height + 2)
                x, y = max(0.0, x - 3), max(0.0, y - 2)
                if right <= x or bottom <= y:
                    raise PowerPointError("The selected text is outside the visible slide.")
                r = Region(x, y, right - x, bottom - y)
                if action.kind in {"draw_arrow", "draw_line"}:
                    points = ((r.x, r.y), (r.x + r.width, r.y + r.height))
            elif action.target_text:
                raise PowerPointError("The source object no longer contains the selected text.")
            if action.kind == "draw_arrow" and r is not None:
                from buddy_desktop.powerpoint_layout import pointer_points

                occupied = []
                for index in range(1, shapes.Count + 1):
                    item = shapes.Item(index)
                    if int(getattr(item, "Id", -1)) == action.source_shape_id:
                        continue
                    bounds = tuple(map(float, (item.Left, item.Top, item.Width, item.Height)))
                    if (
                        bounds[2] * bounds[3]
                        >= action.target.slide_width * action.target.slide_height * 0.85
                    ):
                        continue
                    if bounds[2] > 0 and bounds[3] > 0:
                        occupied.append(Region(*bounds))
                points = pointer_points(
                    r, action.target.slide_width, action.target.slide_height, tuple(occupied)
                )
            elif action.kind == "draw_line" and r is not None:
                points = ((r.x, r.y), (r.x + r.width, r.y + r.height))
        created: list[Any] = []
        names: list[str] = []
        try:
            if action.kind in {"draw_line", "draw_arrow", "draw_freehand", "draw_underline"}:
                if action.kind == "draw_underline" and r is not None:
                    points = (
                        (r.x, r.y + r.height),
                        (r.x + r.width, r.y + r.height),
                    )
                for index, (start, end) in enumerate(zip(points, points[1:], strict=False)):
                    validate_target()
                    line = shapes.AddLine(*start, *end)
                    created.append(line)
                    name = cls._configure_line(
                        line,
                        action.color,
                        arrow=action.kind == "draw_arrow" and index == len(points) - 2,
                    )
                    names.append(name)
            elif (
                action.kind
                in {
                    "draw_rectangle",
                    "draw_rounded_rectangle",
                    "draw_diamond",
                    "draw_triangle",
                    "draw_hexagon",
                    "draw_star",
                }
                and r is not None
            ):
                validate_target()
                shape_type = {
                    "draw_rectangle": 1,
                    "draw_rounded_rectangle": 5,
                    "draw_diamond": 4,
                    "draw_triangle": 7,
                    "draw_hexagon": 10,
                    "draw_star": 92,
                }[action.kind]
                shape = shapes.AddShape(shape_type, r.x, r.y, r.width, r.height)
                created.append(shape)
                names.append(cls._configure_box(shape, action.color, filled=False, transparency=1))
            elif action.kind in {"draw_oval", "filled_oval"} and r is not None:
                validate_target()
                shape = shapes.AddShape(9, r.x, r.y, r.width, r.height)  # msoShapeOval
                created.append(shape)
                names.append(
                    cls._configure_box(
                        shape,
                        action.color,
                        filled=action.kind == "filled_oval",
                        transparency=action.fill_transparency,
                    )
                )
            elif action.kind == "highlight_region" and r is not None:
                names.extend(
                    cls._draw_pen_highlight(shapes, action, r, text_range, validate_target, created)
                )
            elif action.kind == "filled_rectangle" and r is not None:
                validate_target()
                shape = shapes.AddShape(1, r.x, r.y, r.width, r.height)
                created.append(shape)
                names.append(
                    cls._configure_box(
                        shape, action.color, filled=True, transparency=action.fill_transparency
                    )
                )
            elif action.kind in {"text_box", "callout"} and r is not None:
                target_region = r
                if action.auto_place:
                    from buddy_desktop.powerpoint_layout import annotation_box

                    occupied = []
                    for index in range(1, shapes.Count + 1):
                        item = shapes.Item(index)
                        left, top, width, height = map(
                            float, (item.Left, item.Top, item.Width, item.Height)
                        )
                        is_target = (
                            abs(left - target_region.x) < 0.1
                            and abs(top - target_region.y) < 0.1
                            and abs(width - target_region.width) < 0.1
                            and abs(height - target_region.height) < 0.1
                        )
                        if (
                            width * height
                            >= action.target.slide_width * action.target.slide_height * 0.85
                            and not (item.HasTextFrame and item.TextFrame.HasText)
                        ):
                            continue  # Full-slide background artwork is not foreground text.
                        try:
                            if item.HasTextFrame and item.TextFrame.HasText:
                                tr = item.TextFrame.TextRange
                                left, top, width, height = map(
                                    float,
                                    (tr.BoundLeft, tr.BoundTop, tr.BoundWidth, tr.BoundHeight),
                                )
                                if is_target and width > 0 and height > 0:
                                    target_region = Region(left, top, width, height)
                        except (AttributeError, TypeError):
                            pass
                        if width > 0 and height > 0:
                            occupied.append(Region(left, top, width, height))
                    r = annotation_box(
                        target_region,
                        action.target.slide_width,
                        action.target.slide_height,
                        action.text,
                        tuple(occupied),
                    )
                validate_target()
                shape = (
                    shapes.AddShape(5, r.x, r.y, r.width, r.height)
                    if action.kind == "callout"
                    else shapes.AddTextbox(1, r.x, r.y, r.width, r.height)
                )
                created.append(shape)
                names.append(cls._name_shape(shape))
                shape.Fill.Solid()
                shape.Fill.ForeColor.RGB = 0x000000
                shape.Shadow.Visible = 0
                shape.Fill.Transparency = 0
                shape.Line.Visible = -1 if action.kind == "callout" else 0
                shape.Line.ForeColor.RGB = action.color
                shape.Line.Weight = 1.5
                shape.TextFrame.AutoSize = 0
                shape.TextFrame.WordWrap = -1
                shape.TextFrame.MarginLeft = shape.TextFrame.MarginRight = 8
                shape.TextFrame.MarginTop = shape.TextFrame.MarginBottom = 6
                shape.TextFrame.TextRange.Text = action.text
                shape.TextFrame.TextRange.Font.Color.RGB = action.color
                shape.TextFrame.TextRange.Font.Size = 16
                shape.TextFrame2.WordWrap = -1
                shape.TextFrame2.VerticalAnchor = 3  # msoAnchorMiddle
                shape.TextFrame2.AutoSize = 2  # msoAutoSizeTextToFitShape
                if float(shape.TextFrame2.TextRange.BoundHeight) > r.height - 10:
                    raise PowerPointError("The annotation text does not fit safely inside its box.")
                if action.auto_place and action.kind == "callout":
                    end_x = min(
                        max(r.x + r.width / 2, target_region.x),
                        target_region.x + target_region.width,
                    )
                    end_y = min(
                        max(r.y + r.height / 2, target_region.y),
                        target_region.y + target_region.height,
                    )
                    start_x = min(max(end_x, r.x), r.x + r.width)
                    start_y = min(max(end_y, r.y), r.y + r.height)
                    validate_target()
                    leader = shapes.AddLine(start_x, start_y, end_x, end_y)
                    created.append(leader)
                    names.append(cls._configure_line(leader, action.color, arrow=True))
            else:
                raise PowerPointError("Unsupported PowerPoint annotation.")
            return names
        except Exception as exc:
            cleanup_failed = False
            for shape in reversed(created):
                try:
                    shape.Delete()
                except Exception:
                    cleanup_failed = True
            if isinstance(exc, PowerPointError):
                if cleanup_failed:
                    raise PowerPointError(
                        f"{exc} A partially configured shape may remain on the slide; "
                        "inspect it before retrying."
                    ) from None
                raise
            raise PowerPointError(
                "PowerPoint could not create the annotation. "
                + (
                    "A partially configured shape may remain on the slide; inspect it before "
                    "retrying. "
                    if cleanup_failed
                    else "Any partially created shapes were removed. "
                )
                + "The action was not retried."
            ) from None

    @staticmethod
    def _powerpoint_process_running() -> bool:
        try:
            for process in psutil.process_iter(["name"]):
                try:
                    if (process.info["name"] or "").casefold() == "powerpnt.exe":
                        return True
                except psutil.Error:
                    continue
        except psutil.Error:
            return False
        return False

    def _com_modules(self) -> tuple[Any, Any]:
        if self._platform_name != "win32":
            raise PowerPointError("Desktop PowerPoint control is available on Windows only.")
        if self._com_loader is not None:
            return self._com_loader()
        try:
            modules = (
                importlib.import_module("pythoncom"),
                importlib.import_module("win32com.client"),
            )
        except ImportError as exc:
            raise PowerPointError(
                "PowerPoint support is unavailable. Restart Buddy or reinstall its Windows app."
            ) from exc
        return cast(tuple[Any, Any], modules)

    def _start_com(self) -> tuple[Any, Any]:
        pythoncom, client = self._com_modules()
        try:
            if self._progid_probe is not None:
                self._progid_probe()
            else:
                winreg = importlib.import_module("winreg")

                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "PowerPoint.Application\\CLSID"):
                    pass
        except Exception as exc:
            raise PowerPointError(
                "Desktop Microsoft PowerPoint is not installed or registered on this computer."
            ) from exc
        pythoncom.CoInitialize()
        return pythoncom, client

    @staticmethod
    def _end_com(pythoncom: Any) -> None:
        pythoncom.CoUninitialize()

    @staticmethod
    def _window_handle(slideshow: Any, name: str) -> int:
        try:
            handle = slideshow.HWND
            result = int(handle() if callable(handle) else handle)
            if result <= 0:
                raise ValueError("Invalid window handle")
            return result
        except Exception:
            # Some 64-bit Office builds advertise HWND in their type library but
            # reject it through IDispatch. Inspect native window metadata instead;
            # this never sends mouse/keyboard input or uses screen coordinates.
            gui = importlib.import_module("win32gui")
            processes = importlib.import_module("win32process")
            stem = re.escape(Path(name).stem)
            title_pattern = re.compile(
                r"(?:^|\s-\s)\s*" + stem + r"(?:\.pptx)?\s*(?:\s-\s|$)", re.I
            )
            matches: list[int] = []

            def inspect(hwnd: int, _context: object) -> None:
                title = gui.GetWindowText(hwnd)
                kind = gui.GetClassName(hwnd)
                if kind != "screenClass" and not (
                    kind == "PPTFrameClass" and title.startswith("PowerPoint Slide Show")
                ):
                    return
                if not title_pattern.search(title):
                    return
                try:
                    pid = processes.GetWindowThreadProcessId(hwnd)[1]
                    if psutil.Process(pid).name().casefold() == "powerpnt.exe":
                        matches.append(hwnd)
                except psutil.Error:
                    return

            gui.EnumWindows(inspect, None)
            if len(matches) != 1:
                raise PowerPointError(
                    "Cannot uniquely identify the PowerPoint slideshow window. "
                    "Use fullscreen mode or close shows with duplicate filenames, then reconnect."
                ) from None
            return matches[0]

    @staticmethod
    def _snapshot(slideshow: Any) -> PresentationInfo:
        presentation = slideshow.Presentation
        path = str(presentation.FullName)
        name = str(presentation.Name)
        view = slideshow.View
        try:
            slide_index = int(view.Slide.SlideIndex)
        except Exception:
            # Some PowerPoint documents expose the current show position even when the
            # late-bound Slide object is unavailable during slideshow startup.
            try:
                slide_index = int(view.CurrentShowPosition)
            except Exception as exc:
                raise PowerPointError("PowerPoint has not displayed a slide yet.") from exc
        slide_count = int(presentation.Slides.Count)
        if not path or not name or slide_count < 1 or not 1 <= slide_index <= slide_count:
            raise PowerPointError("PowerPoint has not displayed a slide yet.")
        slide = presentation.Slides.Item(slide_index)
        window_id = PowerPointAutomation._window_handle(slideshow, name)
        return PresentationInfo(
            path,
            name,
            slide_index,
            slide_count,
            window_id,
            int(slide.SlideID),
            float(presentation.PageSetup.SlideWidth),
            float(presentation.PageSetup.SlideHeight),
        )

    @staticmethod
    def _validate_file(path: str | Path) -> Path:
        try:
            source = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise PowerPointError("Choose an existing PowerPoint presentation file.") from exc
        if source.suffix.casefold() != ".pptx" or not source.is_file():
            raise PowerPointError("Choose a PowerPoint .pptx presentation.")
        return source

    def launch(self, path: str | Path) -> PresentationInfo:
        """Open a local PPTX read-only in a new PowerPoint instance and start its show."""
        source = self._validate_file(path)
        pythoncom, client = self._start_com()
        try:
            return self._launch_in_com(client, source)
        finally:
            self._end_com(pythoncom)

    def _launch_in_com(self, client: Any, source: Path) -> PresentationInfo:
        try:
            # Dispatch uses PowerPoint's registered running instance so later COM calls
            # from Buddy's worker threads can reconnect to this same application.
            application = client.Dispatch("PowerPoint.Application")
            application.Visible = True
            original_security = application.AutomationSecurity
            try:
                # Disable any embedded automation while Office opens the chosen file.
                application.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
                presentation = application.Presentations.Open(
                    str(source), ReadOnly=-1, Untitled=0, WithWindow=-1
                )
                # SharePoint/OneDrive-backed files can be opened as an HTTPS URL even
                # when the user selected a local synced path. Match the slideshow to
                # the identity Office actually assigned to this opened presentation.
                opened_identity = canonical_path(str(presentation.FullName))
            finally:
                application.AutomationSecurity = original_security
            # Timed decks can finish before Buddy attaches and begins polling. Keep
            # playback under the presenter's control for this read-only session.
            presentation.SlideShowSettings.AdvanceMode = 1  # ppSlideShowManualAdvance
            # PowerPoint's Run method does not consistently return a SlideShowWindow.
            # Discover the newly active show from the owning application instead.
            launched_slideshow = presentation.SlideShowSettings.Run()
            deadline = time.monotonic() + 5
            while True:
                try:
                    # PowerPoint normally returns the new window here, but some Office
                    # builds return None or a stale proxy. Prefer a valid returned window,
                    # then fall back to enumerating the application's active shows.
                    if launched_slideshow is not None:
                        try:
                            info = self._snapshot(launched_slideshow)
                            if info.identity == opened_identity:
                                return info
                        except Exception:
                            pass
                    matches = tuple(
                        info
                        for info in self._all_slideshows(application)
                        if info.identity == opened_identity
                    )
                    if len(matches) == 1:
                        return matches[0]
                    if len(matches) > 1:
                        raise PowerPointError(
                            "More than one slideshow is using that file. "
                            "Close the duplicate and reconnect."
                        )
                except PowerPointError as exc:
                    if str(exc).startswith("More than one slideshow"):
                        raise
                except Exception:
                    # Office may reject calls briefly while bringing the show to front.
                    pass
                if time.monotonic() >= deadline:
                    raise PowerPointError(
                        "PowerPoint opened the file but did not show a slide. "
                        "Check for a PowerPoint prompt, then try again."
                    )
                time.sleep(0.1)
        except PowerPointError:
            raise
        except Exception as exc:
            raise PowerPointError(
                "PowerPoint could not open this presentation or start its slideshow."
            ) from exc

    def _running_slideshows(self) -> tuple[PresentationInfo, ...]:
        # Calling Dispatch with no existing PowerPoint process would start an empty Office
        # instance. Avoid that side effect when checking for ended/closed slideshows.
        if not self._process_probe():
            return ()
        pythoncom, client = self._start_com()
        try:
            return self._list_in_com(client)
        finally:
            self._end_com(pythoncom)

    def _list_in_com(self, client: Any) -> tuple[PresentationInfo, ...]:
        try:
            application = client.Dispatch("PowerPoint.Application")
        except Exception:
            return ()
        try:
            return self._all_slideshows(application)
        except PowerPointError:
            raise
        except Exception as exc:
            raise PowerPointError("Cannot read the active PowerPoint slideshow state.") from exc

    def _all_slideshows(self, application: Any) -> tuple[PresentationInfo, ...]:
        windows = application.SlideShowWindows
        snapshots = []
        for index in range(1, windows.Count + 1):
            window = windows.Item(index)
            try:
                snapshots.append(self._snapshot(window))
            except PowerPointError:
                # A just-starting/transitioning window can briefly lack a current slide.
                # Treat a finished show as gone; keep retrying other transient states.
                try:
                    if int(window.View.State) == 5:  # ppSlideShowDone
                        continue
                except Exception as exc:
                    raise PowerPointError(
                        "PowerPoint is temporarily busy. Buddy will retry the status check."
                    ) from exc
                raise PowerPointError(
                    "PowerPoint is temporarily busy. Buddy will retry the status check."
                ) from None
            except Exception as exc:
                raise PowerPointError(
                    "PowerPoint is temporarily busy. Buddy will retry the status check."
                ) from exc
        return tuple(snapshots)

    def _matching_slideshows(self, application: Any, source: Path) -> tuple[PresentationInfo, ...]:
        identity = canonical_path(source)
        return tuple(
            info for info in self._all_slideshows(application) if info.identity == identity
        )

    def list_slideshows(self) -> tuple[PresentationInfo, ...]:
        """List currently running slideshows for an explicit user selection."""
        return self._running_slideshows()

    def connect(self, path: str | Path) -> PresentationInfo:
        """Attach only when exactly one active slideshow matches the selected full path."""
        identity = canonical_path(path)
        matches = [item for item in self._running_slideshows() if item.identity == identity]
        if not matches:
            raise PowerPointError(
                "That presentation is not running as a slideshow. "
                "Start it in PowerPoint and try again."
            )
        if len(matches) > 1:
            raise PowerPointError(
                "More than one slideshow is using that file. Close the duplicate and reconnect."
            )
        return matches[0]

    def status(self, path: str | Path) -> PresentationInfo | None:
        """Return current state only while the exact selected file remains in a slideshow."""
        identity = canonical_path(path)
        matches = [item for item in self._running_slideshows() if item.identity == identity]
        if len(matches) > 1:
            raise PowerPointError(
                "More than one slideshow is using that file. Disconnect and select one explicitly."
            )
        if not matches:
            return None
        with suppress(Exception):  # Clean-up never blocks or fails the status check.
            self._sweep_left_slides(matches[0])
        return matches[0]

    def _sweep_left_slides(self, current: PresentationInfo) -> None:
        """However the slide changed (clicker, keyboard, mouse or Buddy), the slide on screen
        is a clean view in Buddy's state, as in PDF mode, so Buddy's highlight and zoom on a
        slide that is no longer shown are cleared (#270). Presenter drawings stay."""
        stale = [
            key
            for key in self._highlight_names
            if key[:2] == current.slide_key[:2] and key != current.slide_key
        ]
        zoom_left = (
            self._zoom_slide_key is not None
            and self._zoom_slide_key[:2] == current.slide_key[:2]
            and self._zoom_slide_key != current.slide_key
        )
        if zoom_left:
            self.release_zoom()  # Instant, as a slide change is in PDF mode.
            self._zoom_window_id = None
            self._zoom_slide_key = None
        if not stale:
            return
        pythoncom, client = self._start_com()
        try:
            application = client.Dispatch("PowerPoint.Application")
            windows = application.SlideShowWindows
            window = next(
                windows.Item(i)
                for i in range(1, windows.Count + 1)
                if canonical_path(str(windows.Item(i).Presentation.FullName)) == current.identity
            )
            for key in stale:
                names = self._highlight_names.pop(key, [])
                slide = window.Presentation.Slides.FindBySlideID(key[2])
                remaining = self._delete_named_shapes(slide, names, fade=False)
                gone = set(names) - set(remaining)
                groups = self._annotation_groups.get(key, [])
                groups[:] = [[name for name in group if name not in gone] for group in groups]
                groups[:] = [group for group in groups if group]
                if remaining:
                    self._highlight_names[key] = remaining
        finally:
            self._end_com(pythoncom)

    def _target_window(self, application: Any, expected: PresentationInfo) -> Any:
        windows = application.SlideShowWindows
        matches = [
            windows.Item(i)
            for i in range(1, windows.Count + 1)
            if canonical_path(str(windows.Item(i).Presentation.FullName)) == expected.identity
        ]
        if len(matches) != 1:
            raise PowerPointError("The selected slideshow is unavailable or ambiguous. Reconnect.")
        window = matches[0]
        current = self._snapshot(window)
        if current.slide_key != expected.slide_key or current.slide_index != expected.slide_index:
            raise PowerPointError("The slideshow changed. Wait for Buddy to refresh and try again.")
        if int(window.View.State) not in {1, 2}:
            raise PowerPointError(
                "Return PowerPoint to a visible slide before using these controls."
            )
        return window

    def preview(self, expected: PresentationInfo) -> PowerPointFrame:
        """Export a bounded static reference image; never retain private preview files."""
        if not self._process_probe():
            raise PowerPointError("PowerPoint is no longer running. Reconnect to a slideshow.")
        pythoncom, client = self._start_com()
        try:
            application = client.Dispatch("PowerPoint.Application")
            window = self._target_window(application, expected)
            width = 1280
            height = max(1, round(width * expected.slide_height / expected.slide_width))
            if height > 2560:
                height = 2560
                width = max(1, round(height * expected.slide_width / expected.slide_height))
            with tempfile.TemporaryDirectory(prefix="buddy-powerpoint-") as folder:
                image_path = Path(folder) / "slide.png"
                window.Presentation.Slides.Item(expected.slide_index).Export(
                    str(image_path), "PNG", width, height
                )
                with image_path.open("rb") as stream:
                    png = stream.read(16 * 1024 * 1024 + 1)
                if len(png) > 16 * 1024 * 1024:
                    raise PowerPointError("The PowerPoint preview exceeds its size limit.")
            self._target_window(application, expected)
            return PowerPointFrame(expected, png)
        except PowerPointError:
            raise
        except Exception as exc:
            raise PowerPointError(
                "PowerPoint could not export the slide preview. Fully download the file and retry."
            ) from exc
        finally:
            self._end_com(pythoncom)

    def execute(
        self,
        action: PowerPointAction,
        *,
        expected_runtime: str | None = None,
        commit_guard: Callable[[], bool] | None = None,
    ) -> PowerPointActionResult:
        """The only action entry point; caller strings never become COM method names."""
        if not isinstance(action, PowerPointAction):
            raise PowerPointError("Unsupported PowerPoint action.")
        action.validate()
        if not self._process_probe():
            raise PowerPointError("PowerPoint is no longer running. Reconnect to a slideshow.")
        pythoncom, client = self._start_com()
        try:
            application = client.Dispatch("PowerPoint.Application")
            if expected_runtime is not None and (
                f"{application.Version}.{application.Build}" != expected_runtime
            ):
                raise PowerPointError("Office changed since validation. Revalidate this action.")

            def verified_window() -> Any:
                if commit_guard is not None and not commit_guard():
                    raise PowerPointError(
                        "The presentation changed before this action could apply."
                    )
                return self._target_window(application, action.target)

            window = verified_window()
            info = self._snapshot(window)
            view = window.View
            if self._zoom_window_id == info.window_id and action.kind not in {
                "zoom_region",
                "reset_zoom",
                "reset_view",  # Zooms out smoothly below, then clears annotations.
                "highlight_region",  # Highlighting keeps the zoom, as in PDF mode.
            }:
                self.release_zoom()
                view.GotoSlide(info.slide_index, 0)
                self._zoom_window_id = None
            if action.kind in {"zoom_region", "reset_zoom"}:
                if action.kind == "zoom_region" and action.region is not None:
                    if action.source_shape_id is not None:
                        source = self._source_shape(
                            window.Presentation.Slides.Item(info.slide_index).Shapes,
                            action.source_shape_id,
                        )
                        actual = tuple(
                            map(float, (source.Left, source.Top, source.Width, source.Height))
                        )
                        expected = (
                            action.region.x,
                            action.region.y,
                            action.region.width,
                            action.region.height,
                        )
                        if action.target_text or any(
                            not math.isfinite(a) or abs(a - b) > 0.5
                            for a, b in zip(actual, expected, strict=True)
                        ):
                            raise PowerPointError(
                                "The saved zoom target differs from the source object."
                            )
                    view.PointerType = 1
                    # Retain cleanup ownership even if confirmation fails after input.
                    driver = self._zoom_driver()
                    # As in PDF mode, the glass marks only a zoom into a smaller area.
                    session = self._magnifier_session
                    still_zoomed = session is not None and session.owned is not None
                    previous = self._zoom_region if still_zoomed else None
                    zooming_in = previous is None or (
                        action.region.width * action.region.height
                        < previous.width * previous.height
                    )
                    lens = (
                        self._place_lens(
                            window.Presentation.Slides.Item(info.slide_index), info, action.region
                        )
                        if zooming_in
                        else []
                    )
                    self._zoom_region = action.region
                    self._zoom_slide_key = info.slide_key
                    self._zoom_window_id = info.window_id
                    if lens:
                        time.sleep(LENS_HOLD_MS / 1000)  # The glass rests on the target first.
                    try:
                        driver.on_zoom_step = lambda t: self._drop_lens(lens, t)
                        driver.zoom(info, action.region, verified_window)
                    finally:
                        self._drop_lens(lens, 1.0)
                else:
                    self._zoom_out(window, info)
                    view.GotoSlide(info.slide_index, 0)
                    self._zoom_window_id = None
            elif action.kind in {"next_slide", "previous_slide", "go_to_slide"}:
                target = (
                    info.slide_index + 1
                    if action.kind == "next_slide"
                    else info.slide_index - 1
                    if action.kind == "previous_slide"
                    else action.slide_number
                )
                if target is None or not 1 <= target <= info.slide_count:
                    raise PowerPointError("Already at the first or last slide.")
                self._clear_highlights(window, info)
                view.GotoSlide(target, 0)  # Direct slide navigation; preserve animation state.
                deadline = time.monotonic() + 2
                while self._snapshot(window).slide_index != target:
                    if time.monotonic() >= deadline:
                        raise PowerPointError("PowerPoint has not confirmed the requested slide.")
                    time.sleep(0.03)
            elif action.kind == "set_pointer_tool":
                pointer_types = {"arrow": 1, "pen": 2}
                if action.pointer_tool == "pen":
                    view.PointerColor.RGB = action.color
                view.PointerType = pointer_types[action.pointer_tool or "arrow"]
            elif action.kind in {"erase_drawing", "reset_view"}:
                if action.kind == "reset_view" and self._zoom_window_id == info.window_id:
                    self._zoom_out(window, info)
                    view.GotoSlide(info.slide_index, 0)
                    self._zoom_window_id = None
                slide = window.Presentation.Slides.Item(info.slide_index)
                # Office 16 can leave native pen marks visible when EraseDrawing is
                # called while the pen pointer remains active. Return to the arrow
                # first so clearing removes the stroke layer before Buddy redraws.
                view.PointerType = 1
                view.EraseDrawing()
                remaining = self._delete_all_managed_shapes(slide)
                self._retain_annotation_groups(info.slide_key, remaining)
                if remaining:
                    raise PowerPointError(
                        "PowerPoint could not erase every Buddy annotation. Remaining "
                        "annotations are still tracked; retry the erase."
                    )
                self._annotation_groups.pop(info.slide_key, None)
                self._highlight_names.pop(info.slide_key, None)
            elif action.kind == "undo_annotation":
                groups = self._annotation_groups.get(info.slide_key, [])
                if not groups:
                    raise PowerPointError("There is no Buddy annotation to undo on this slide.")
                remaining = self._delete_named_shapes(
                    window.Presentation.Slides.Item(info.slide_index), groups[-1]
                )
                if remaining:
                    groups[-1] = remaining
                    raise PowerPointError(
                        "PowerPoint could not undo this annotation. It is still tracked; "
                        "retry the undo."
                    )
                groups.pop()
            elif action.kind == "erase_region" and action.region is not None:
                self._delete_managed_shapes_in_region(
                    window.Presentation.Slides.Item(info.slide_index), info.slide_key, action.region
                )
            else:
                # Each annotation is a named slide object. This avoids the slideshow
                # DrawLine layer's stale-ink behavior after EraseDrawing, and lets Buddy
                # remove only its own ink while preserving the underlying slide content.
                self._target_window(application, action.target)
                slide = window.Presentation.Slides.Item(info.slide_index)
                if action.kind == "highlight_region":
                    # One highlight at a time, as in PDF mode: the previous one fades away.
                    self._replace_highlight(slide, info)
                names = self._create_annotation_shapes(
                    slide, action, lambda: self._target_window(application, action.target)
                )
                if names:
                    self._annotation_groups.setdefault(info.slide_key, []).append(names)
                    if action.kind == "highlight_region":
                        self._highlight_names.setdefault(info.slide_key, []).extend(names)
            if action.kind not in {"next_slide", "previous_slide", "go_to_slide"}:
                self._target_window(application, action.target)
            return PowerPointActionResult(action, self._snapshot(window))
        except PowerPointError:
            raise
        except Exception as exc:
            if action.kind in {"zoom_region", "reset_zoom"}:
                raise PowerPointError(
                    "PowerPoint could not confirm zoom. Return to its slideshow, then try "
                    "Reset zoom. The command was not retried."
                ) from exc
            raise PowerPointError(
                "PowerPoint could not finish the action. Check the slide; erase ink if needed. "
                "The action was not retried."
            ) from exc
        finally:
            self._end_com(pythoncom)

    def _zoom_driver(self) -> Any:
        from buddy_desktop.powerpoint_zoom import WindowsPowerPointZoom

        driver = (self._zoom_factory or WindowsPowerPointZoom)()
        if self._zoom_factory is None:
            if self._magnifier_session is None:
                self._magnifier_session = driver.magnifier
            else:
                driver.magnifier = self._magnifier_session
        return driver

    def _replace_highlight(self, slide: Any, info: PresentationInfo) -> None:
        names = self._highlight_names.pop(info.slide_key, [])
        if not names:
            return
        remaining = self._delete_named_shapes(slide, names)
        self._forget(info, set(names) - set(remaining))
        if remaining:
            self._highlight_names[info.slide_key] = remaining

    def _forget(self, info: PresentationInfo, gone: set[str]) -> None:
        groups = self._annotation_groups.get(info.slide_key, [])
        groups[:] = [[name for name in group if name not in gone] for group in groups]
        groups[:] = [group for group in groups if group]

    def _clear_highlights(self, window: Any, info: PresentationInfo) -> None:
        """Remove Buddy's highlights from the slide being left, without a fade (it is leaving).

        Buddy treats a new slide as a clean view (as PDF mode shows it), so a highlight left
        behind would be on screen when the presenter returns while Buddy believed the slide
        clear, and "remove the highlight" was then refused as nothing to remove.
        """
        names = self._highlight_names.pop(info.slide_key, [])
        if not names:
            return
        slide = window.Presentation.Slides.Item(info.slide_index)
        remaining = self._delete_named_shapes(slide, names, fade=False)
        self._forget(info, set(names) - set(remaining))
        if remaining:
            self._highlight_names[info.slide_key] = remaining

    def _zoom_out(self, window: Any, info: PresentationInfo) -> None:
        """Glide smoothly back to the full slide (no glass on the way out)."""
        if self._magnifier_session is not None:
            self._magnifier_session.release(animate=True)

    @staticmethod
    def _place_lens(slide: Any, info: PresentationInfo, region: Region) -> list[Any]:
        """Place Buddy's magnifying glass around ``region``: one full-slide picture.

        It appears at once (no moving parts, so nothing shivers). It is decoration only: if
        PowerPoint cannot show it, the zoom simply goes ahead.
        """
        from buddy_desktop.action_motion import lens_circle
        from buddy_desktop.zoom_lens import magnifier_png

        try:
            circle = lens_circle(region, info.slide_width, info.slide_height)
            path = magnifier_png(info.slide_width, info.slide_height, circle, 1920)
            try:
                picture = slide.Shapes.AddPicture(
                    str(path), 0, -1, 0, 0, info.slide_width, info.slide_height
                )
            finally:
                with contextlib.suppress(OSError):
                    path.unlink()
            picture.Name = "BuddyLens_" + uuid.uuid4().hex
        except Exception:
            return []
        return [picture]

    @staticmethod
    def _drop_lens(lens: list[Any], progress: float) -> None:
        """Remove the glass once the zoom is under way (it never stays on the slide)."""
        from buddy_desktop.action_motion import LENS_FADE_FRACTION

        if lens and progress >= LENS_FADE_FRACTION:
            picture = lens.pop()
            for _attempt in range(20):
                try:
                    picture.Delete()
                    return
                except Exception:
                    time.sleep(0.05)

    def release_zoom(self) -> None:
        if self._magnifier_session is not None:
            self._magnifier_session.release()
