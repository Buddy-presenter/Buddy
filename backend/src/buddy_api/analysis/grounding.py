"""Resolve model targets against PDFium geometry before storing an action.

Model coordinates are only coarse search hints. Highlight rectangles come from source
glyph/word geometry; visual zoom rectangles snap to a unique PDF object or are omitted.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import subprocess
import unicodedata
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from itertools import islice

import pypdfium2 as pdfium  # type: ignore[import-untyped]
import pypdfium2.raw as raw  # type: ignore[import-untyped]

from buddy_api.analysis.contracts import (
    MAX_GENERATED_ACTIONS_PER_DECK,
    GroundingMethod,
    GroundingTrace,
    Manifest,
    Region,
)
from buddy_api.analysis.provider import ModelAction, ModelOutput, ModelSlide
from buddy_api.analysis.text_candidates import TextCandidate
from buddy_api.extraction.contracts import Extraction, ExtractionError

MAX_PAGE_OBJECTS = 5000
MAX_AUTO_ACTIONS_PER_PAGE = 1000
MAX_AUTO_ACTIONS_PER_DECK = 10_000
MAX_TAG_NODES = 5000
MAX_TAG_DEPTH = 32
MAX_TEXT_CHARACTERS = 2_000_000
MAX_OCR_PAGES = 100
MAX_OCR_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_OCR_PIXELS = 16_777_216
OCR_TIMEOUT_SECONDS = 4
MIN_OCR_CONFIDENCE = 65.0

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*|[^\w\s]", re.UNICODE)


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.width / 2, self.y + self.height / 2


@dataclass(frozen=True)
class OcrWord:
    text: str
    confidence: float
    rect: Rect


def _tokens(value: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", value).replace("’", "'").casefold()
    return tuple(_WORD.findall(normalized))


def _clamp(rect: Rect, width: int, height: int) -> Rect | None:
    left, top = max(0.0, rect.x), max(0.0, rect.y)
    right, bottom = min(float(width), rect.right), min(float(height), rect.bottom)
    if right <= left or bottom <= top:
        return None
    return Rect(left, top, right - left, bottom - top)


def _from_page_points(
    rect: tuple[float, float, float, float], converter: object, width: int, height: int
) -> Rect | None:
    left, bottom, right, top = rect
    if not all(math.isfinite(value) for value in rect) or right <= left or top <= bottom:
        return None
    transform = converter.to_bitmap  # type: ignore[attr-defined]
    corners = (
        transform(left, bottom),
        transform(left, top),
        transform(right, bottom),
        transform(right, top),
    )
    xs = [float(point[0]) for point in corners]
    ys = [float(point[1]) for point in corners]
    return _clamp(Rect(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)), width, height)


def _union(rects: Iterable[Rect]) -> Rect | None:
    items = tuple(rects)
    if not items:
        return None
    left, top = min(r.x for r in items), min(r.y for r in items)
    right, bottom = max(r.right for r in items), max(r.bottom for r in items)
    if right <= left or bottom <= top:
        return None
    return Rect(left, top, right - left, bottom - top)


def _same_visual_line(rects: Iterable[Rect]) -> bool:
    """Reject rectangles spanning multiple text baselines, including rotated lines."""
    items = tuple(rects)
    if not items:
        return False
    center_x = [rect.x + rect.width / 2 for rect in items]
    center_y = [rect.y + rect.height / 2 for rect in items]
    median_width = sorted(rect.width for rect in items)[len(items) // 2]
    median_height = sorted(rect.height for rect in items)[len(items) // 2]
    horizontal = max(center_y) - min(center_y) <= max(2.0, median_height * 0.65)
    vertical = max(center_x) - min(center_x) <= max(2.0, median_width * 0.65)
    return horizontal or vertical


def _matches_text(
    page: object,
    textpage: object,
    quote: str,
    width: int,
    height: int,
    converter: object,
    *,
    allow_multiline: bool = False,
) -> list[Rect]:
    matches: list[Rect] = []
    with closing(
        textpage.search(quote, match_case=False, match_whole_word=True)  # type: ignore[attr-defined]
    ) as searcher:
        while (match := searcher.get_next()) is not None:
            start, count = match
            boxes = []
            for index in range(start, start + count):
                char = textpage.get_text_range(index, 1)  # type: ignore[attr-defined]
                if not char or char.isspace():
                    continue
                box = textpage.get_charbox(index)  # type: ignore[attr-defined]
                converted = _from_page_points(box, converter, width, height)
                if converted is not None and converted.area > 0:
                    boxes.append(converted)
            if (rect := _union(boxes)) is not None and (
                allow_multiline or _same_visual_line(boxes)
            ):
                matches.append(rect)
            if len(matches) > 16:
                break
    if not matches:
        source_text = textpage.get_text_bounded()  # type: ignore[attr-defined]
        normalized_quote = " ".join(unicodedata.normalize("NFKC", quote).casefold().split())
        normalized_source = " ".join(unicodedata.normalize("NFKC", source_text).casefold().split())
        if normalized_quote and (
            allow_multiline
            or normalized_quote != " ".join(quote.casefold().split())
            or normalized_source != " ".join(source_text.casefold().split())
        ):
            matches = _matches_normalized_text(
                textpage,
                source_text,
                normalized_quote,
                width,
                height,
                converter,
                allow_multiline=allow_multiline,
            )
    return matches


def _matches_normalized_text(
    textpage: object,
    source_text: str,
    normalized_quote: str,
    width: int,
    height: int,
    converter: object,
    *,
    allow_multiline: bool = False,
) -> list[Rect]:
    """Map compatibility-normalized text back to its original source glyphs.

    NFKC can expand a ligature into several characters or combine a base character
    with a mark. Every normalized output character therefore maps back to the full
    source cluster that produced it; emitted geometry still comes only from source
    glyph boxes.
    """
    char_count = textpage.count_chars()  # type: ignore[attr-defined]
    source_chars = list(source_text)
    if len(source_chars) != char_count:
        return []
    normalized_chars: list[str] = []
    source_indices: list[tuple[tuple[int, int], ...]] = []
    index = 0
    while index < len(source_chars):
        cluster_end = index + 1
        while cluster_end < len(source_chars) and unicodedata.combining(source_chars[cluster_end]):
            cluster_end += 1
        cluster = "".join(source_chars[index:cluster_end])
        normalized_cluster = unicodedata.normalize("NFKC", cluster).casefold()
        if normalized_cluster.isspace():
            if normalized_chars and normalized_chars[-1] == " ":
                source_indices[-1] = (*source_indices[-1], (index, cluster_end))
            else:
                normalized_chars.append(" ")
                source_indices.append(((index, cluster_end),))
        else:
            normalized_chars.extend(normalized_cluster)
            source_indices.extend([((index, cluster_end),)] * len(normalized_cluster))
        index = cluster_end

    normalized_text = "".join(normalized_chars)
    expected_source = " ".join(unicodedata.normalize("NFKC", source_text).casefold().split())
    if normalized_text != expected_source:
        # Defensive consistency check: any unexpected PDFium/source-text mapping
        # prevents guessing at glyph positions.
        return []
    matches: list[Rect] = []
    start = 0
    while (start := normalized_text.find(normalized_quote, start)) >= 0:
        stop = start + len(normalized_quote)
        if (
            normalized_quote[0].isalnum()
            and start > 0
            and (normalized_text[start - 1].isalnum() or normalized_text[start - 1] == "_")
        ) or (
            normalized_quote[-1].isalnum()
            and stop < len(normalized_text)
            and (normalized_text[stop].isalnum() or normalized_text[stop] == "_")
        ):
            start += max(1, len(normalized_quote))
            continue
        source_range = source_indices[start:stop]
        glyph_indices = sorted(
            {
                source_index
                for source_ranges in source_range
                for first, end in source_ranges
                for source_index in range(first, end)
            }
        )
        boxes = []
        for glyph_index in glyph_indices:
            if glyph_index >= len(source_chars) or source_chars[glyph_index].isspace():
                continue
            converted = _from_page_points(
                textpage.get_charbox(glyph_index),  # type: ignore[attr-defined]
                converter,
                width,
                height,
            )
            if converted is not None and converted.area > 0:
                boxes.append(converted)
        if (rect := _union(boxes)) is not None and (allow_multiline or _same_visual_line(boxes)):
            matches.append(rect)
        if len(matches) > 16:
            break
        start += max(1, len(normalized_quote))
    return matches


def _adjacent_on_visual_line(previous: Rect, candidate: Rect) -> bool:
    """Return whether two word boxes are adjacent on one horizontal or vertical line."""
    vertical_overlap = max(
        0.0, min(previous.bottom, candidate.bottom) - max(previous.y, candidate.y)
    )
    horizontal_overlap = max(
        0.0, min(previous.right, candidate.right) - max(previous.x, candidate.x)
    )
    horizontal_line = (
        vertical_overlap >= min(previous.height, candidate.height) * 0.5
        and candidate.x >= previous.x
        and candidate.x - previous.right <= max(previous.height, candidate.height) * 2.0
    )
    vertical_line = (
        previous.height > previous.width * 1.25
        and candidate.height > candidate.width * 1.25
        and horizontal_overlap >= min(previous.width, candidate.width) * 0.5
        and candidate.y >= previous.y
        and candidate.y - previous.bottom <= max(previous.width, candidate.width) * 2.0
    )
    return horizontal_line or vertical_line


def _matches_text_words(
    page: object,
    textpage: object,
    quote: str,
    width: int,
    height: int,
    converter: object,
) -> list[Rect]:
    """Match exact words geometrically when PDF text blocks break phrase search.

    PDF producers often store visually adjacent words in separate text objects, so
    PDFium's phrase search cannot find the full quote. Word search preserves glyph
    geometry; this fallback only joins consecutive words that share a visual line.
    It deliberately declines wrapped phrases rather than drawing a paragraph box.
    """
    tokens = tuple(token for token in _tokens(quote) if any(char.isalnum() for char in token))
    if not 2 <= len(tokens) <= 32:
        return []
    word_matches: list[list[Rect]] = []
    for token in tokens:
        matches = _matches_text(page, textpage, token, width, height, converter)
        # Repeated/common tokens can create an unbounded combinatorial search. If
        # the page itself does not disambiguate them geometrically, abstain.
        if not matches or len(matches) > 64:
            return []
        word_matches.append(matches)
    paths: list[tuple[Rect, ...]] = [(rect,) for rect in word_matches[0]]
    for candidates in word_matches[1:]:
        next_paths = [
            (*path, candidate)
            for path in paths
            for candidate in candidates
            if _adjacent_on_visual_line(path[-1], candidate)
        ]
        if not next_paths or len(next_paths) > 256:
            return []
        paths = next_paths
    output = []
    for path in paths:
        if (rect := _union(path)) is not None:
            output.append(rect)
        if len(output) > 16:
            return []
    return output


def _ocr_words(page: object, width: int, height: int) -> list[OcrWord]:
    page_width, page_height = page.get_size()  # type: ignore[attr-defined]
    scale = min(3.0, math.sqrt(MAX_OCR_PIXELS / (page_width * page_height)))
    scale = max(1.0, scale)
    bitmap = page.render(  # type: ignore[attr-defined]
        scale=scale,
        may_draw_forms=False,
        force_bitmap_format=raw.FPDFBitmap_BGRA,
    )
    bitmap_width, bitmap_height = bitmap.width, bitmap.height
    try:
        rendered = bitmap.to_pil()
        image = rendered.convert("RGB")
        rendered.close()
        stream = io.BytesIO()
        try:
            image.save(stream, format="PNG", optimize=False)
            result = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6", "tsv"],
                input=stream.getvalue(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=OCR_TIMEOUT_SECONDS,
                check=False,
            )
        finally:
            image.close()
            stream.close()
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    finally:
        bitmap.close()
    if result.returncode != 0 or len(result.stdout) > MAX_OCR_OUTPUT_BYTES:
        return []
    try:
        rows = csv.DictReader(
            io.StringIO(result.stdout.decode("utf-8", errors="replace")), delimiter="\t"
        )
        scale_x, scale_y = width / bitmap_width, height / bitmap_height
        words: list[OcrWord] = []
        for row in rows:
            if row.get("level") != "5" or not (text := (row.get("text") or "").strip()):
                continue
            try:
                confidence = float(row["conf"])
                x, y = int(row["left"]), int(row["top"])
                w, h = int(row["width"]), int(row["height"])
            except (KeyError, TypeError, ValueError):
                continue
            if confidence < MIN_OCR_CONFIDENCE or w < 1 or h < 1:
                continue
            words.append(
                OcrWord(text, confidence, Rect(x * scale_x, y * scale_y, w * scale_x, h * scale_y))
            )
        return words
    except (csv.Error, UnicodeError):
        return []


def _adjacent_text_flow(previous: Rect, candidate: Rect) -> bool:
    """Recognize a same-line word or its continuation on the next text line."""
    if _adjacent_on_visual_line(previous, candidate):
        return True
    line_height = max(previous.height, candidate.height)
    vertical_gap = candidate.y - previous.bottom
    return 0 <= vertical_gap <= line_height * 2.5 and candidate.x <= previous.x + line_height * 5.0


def _match_ocr(words: list[OcrWord], quote: str, *, allow_multiline: bool = False) -> list[Rect]:
    target = _tokens(quote)
    if not target:
        return []
    tokens = [_tokens(word.text) for word in words]
    matches = []
    for start in range(len(tokens)):
        flat: list[str] = []
        end = start
        while end < len(tokens) and len(flat) < len(target):
            flat.extend(tokens[end])
            end += 1
        if tuple(flat) == target:
            selected = words[start:end]
            selected_rects = [word.rect for word in selected]
            if (
                selected
                and all(word.confidence >= MIN_OCR_CONFIDENCE for word in selected)
                and (allow_multiline or _same_visual_line(selected_rects))
                and all(
                    (
                        _adjacent_text_flow(previous.rect, current.rect)
                        if allow_multiline
                        else _adjacent_on_visual_line(previous.rect, current.rect)
                    )
                    for previous, current in zip(selected, selected[1:], strict=False)
                )
                and (rect := _union(selected_rects)) is not None
            ):
                matches.append(rect)
    return matches[:17]


def _choose_match(matches: list[Rect], hint: Rect, width: int, height: int) -> Rect | None:
    if len(matches) == 1:
        return matches[0]
    if not matches:
        return None
    hx, hy = hint.center
    diagonal = math.hypot(width, height)
    ranked = sorted(
        (math.hypot(rect.center[0] - hx, rect.center[1] - hy), rect) for rect in matches
    )
    # Model geometry may disambiguate repeated exact phrases, but cannot pull the
    # match far from the source region or decide between nearly tied occurrences.
    if ranked[0][0] <= diagonal * 0.12 and ranked[1][0] - ranked[0][0] >= diagonal * 0.025:
        return ranked[0][1]
    return None


def _hint(action: ModelAction, width: int, height: int) -> Rect | None:
    if not all(math.isfinite(v) for v in (action.x, action.y, action.width, action.height)):
        return None
    return _clamp(Rect(action.x, action.y, action.width, action.height), width, height)


def _complete_sentence_target(value: str | None) -> bool:
    """Reject physical-line fragments before they can become saved highlights."""
    if not value:
        return False
    normalized = " ".join(value.split()).strip()
    terminal = normalized.rstrip("\"'”’)]}»").rstrip()
    if not terminal or terminal[-1] not in ".!?…。！？":
        return False
    first = next((char for char in normalized.lstrip("\"'“‘([{«") if char.isalnum()), "")
    return bool(first and (first.isupper() or first.isdigit()))


def _target_kind_is_consistent(action: ModelAction) -> bool:
    """Validate model-provided semantic labels at the persistence boundary."""
    if action.target_kind == "unspecified":
        return True  # Deterministic/test providers predating the Bedrock contract.
    if action.type == "zoom_region":
        return action.target_kind == "visual"
    if action.target_kind == "visual":
        return False
    if action.target_kind == "key_sentence":
        return _complete_sentence_target(action.target_text)
    if action.target_kind == "key_number":
        return bool(action.target_text and any(char.isdigit() for char in action.target_text))
    if action.target_kind == "key_formula":
        return _formula_target(action.target_text)
    if action.target_kind == "paragraph":
        return bool(action.target_text and action.target_text.strip())
    return True


def _target_is_covered_by_entity(target_text: str | None, candidates: Iterable[object]) -> bool:
    """Whether a model text target belongs to one complete source-measured entity."""
    if not target_text:
        return False
    target = _tokens(target_text)
    if not target:
        return False
    for candidate in candidates:
        candidate_text = getattr(candidate, "text", None)
        entity = _tokens(candidate_text) if isinstance(candidate_text, str) else ()
        if len(target) <= len(entity) and any(
            entity[index : index + len(target)] == target
            for index in range(len(entity) - len(target) + 1)
        ):
            return True
    return False


def _entity_action(candidate: TextCandidate, purpose: str | None = None) -> ModelAction:
    """Create a complete text-entity action using its measured source geometry."""
    kind = candidate.kind
    text = candidate.text
    region = candidate.region
    labels = {
        "title": "slide title",
        "heading": "section heading",
        "bullet": "bullet point",
        "paragraph": "paragraph",
        "table_row": "table row",
    }
    excerpt = text if len(text) <= 150 else text[:147].rstrip() + "…"
    description = purpose or f"Highlight {labels.get(kind, 'text')}: {excerpt}"
    return ModelAction(
        type="highlight_region",
        target_kind=kind,
        purpose=description[:512],
        target_text=text,
        target_id=candidate.id,
        x=region.x,
        y=region.y,
        width=region.width,
        height=region.height,
    )


def _trace_text_excerpt(value: str | None) -> str | None:
    """Keep the public trace readable within its existing rollback-safe bound."""
    if value is None or len(value) <= 256:
        return value
    return value[:255].rstrip() + "…"


def _formula_target(value: str | None) -> bool:
    """Accept symbolic equations without digits while rejecting prose fragments."""
    if not value:
        return False
    normalized = " ".join(value.split())
    allowed_symbols = "_()[]{}.,+-−×÷*/^%=<>≤≥≈≠∑√π∞|·"
    if not all(char.isalnum() or char.isspace() or char in allowed_symbols for char in normalized):
        return False
    # A meaningful formula needs visible operands around at least one relation or
    # binary arithmetic operator. This accepts e.g. F = ma and a + b = c without
    # relying on digits, while rejecting an isolated operator or ordinary text.
    return (
        re.search(
            r"[\w)\]}]\s*(?:<=|>=|!=|==|=|≤|≥|≈|≠|[+−×÷*/^%<>-])\s*[\w([{]",
            normalized,
        )
        is not None
    )


def _padded(rect: Rect, width: int, height: int, *, zoom: bool) -> Rect:
    if zoom:
        pad_x, pad_y = max(12.0, rect.width * 0.20), max(12.0, rect.height * 0.45)
    else:
        pad_x, pad_y = 1.5, 1.5
    return (
        _clamp(
            Rect(rect.x - pad_x, rect.y - pad_y, rect.width + 2 * pad_x, rect.height + 2 * pad_y),
            width,
            height,
        )
        or rect
    )


def _tagged_content_ids(page: object) -> set[int]:
    """Read bounded PDF structure-tree MCIDs; malformed tags are only ignored hints."""
    tree = raw.FPDF_StructTree_GetForPage(page)
    if not tree:
        return set()
    try:
        root_count = raw.FPDF_StructTree_CountChildren(tree)
        if not 0 <= root_count <= MAX_TAG_NODES:
            return set()
        pending = [
            (raw.FPDF_StructTree_GetChildAtIndex(tree, index), 1) for index in range(root_count)
        ]
        ids: set[int] = set()
        visited = 0
        while pending:
            element, depth = pending.pop()
            if not element:
                continue
            visited += 1
            if visited > MAX_TAG_NODES or depth > MAX_TAG_DEPTH:
                return set()
            count = raw.FPDF_StructElement_GetMarkedContentIdCount(element)
            if count > MAX_TAG_NODES:
                return set()
            if count > 0:
                for index in range(count):
                    mcid = raw.FPDF_StructElement_GetMarkedContentIdAtIndex(element, index)
                    if mcid >= 0:
                        ids.add(mcid)
            child_count = raw.FPDF_StructElement_CountChildren(element)
            if not 0 <= child_count <= MAX_TAG_NODES:
                return set()
            for index in range(child_count):
                child = raw.FPDF_StructElement_GetChildAtIndex(element, index)
                if child:
                    pending.append((child, depth + 1))
                else:
                    mcid = raw.FPDF_StructElement_GetChildMarkedContentID(element, index)
                    if mcid >= 0:
                        ids.add(mcid)
                if len(ids) > MAX_TAG_NODES:
                    return set()
        return ids
    except Exception:
        # Tagged-PDF support is experimental in the bundled PDFium API. A malformed
        # tree cannot be allowed to prevent valid source glyph/object geometry use.
        return set()
    finally:
        raw.FPDF_StructTree_Close(tree)


def _object_rects(
    page: object, converter: object, width: int, height: int
) -> tuple[list[tuple[int, Rect]], list[tuple[int, Rect]]]:
    output = []
    tagged = []
    tagged_ids = _tagged_content_ids(page)
    for index, obj in enumerate(page.get_objects()):  # type: ignore[attr-defined]
        if index >= MAX_PAGE_OBJECTS:
            return [], []
        if obj.type not in {
            raw.FPDF_PAGEOBJ_IMAGE,
            raw.FPDF_PAGEOBJ_PATH,
            raw.FPDF_PAGEOBJ_SHADING,
        }:
            continue
        rect = _from_page_points(obj.get_bounds(), converter, width, height)
        if rect is None:
            continue
        # Degenerate decorations are not useful targets. Keep large images available
        # for recognizing an internal crop, but never offer the whole page as a zoom.
        page_area = width * height
        if rect.area < page_area * 0.00002:
            continue
        output.append((obj.type, rect))
        if tagged_ids and raw.FPDFPageObj_GetMarkedContentID(obj.raw) in tagged_ids:
            tagged.append((obj.type, rect))
    return output, tagged


def _source_visual_inventory_actions(
    objects: list[tuple[int, Rect]],
    width: int,
    height: int,
    max_actions: int,
) -> tuple[list[ModelAction], bool]:
    """Add source-measured visual focus targets without inventing prose actions.

    This source inventory adds every measurable embedded image and spatially connected
    vector group. Text entity inventory is built separately from PDFium glyph geometry.
    """
    limited = False
    # Every embedded raster object is independently focusable. Vector artwork is
    # grouped by a bounded spatial index, independently of the semantic model.
    actions: list[ModelAction] = []
    has_flattened_page = False
    for kind, rect in objects:
        if kind == raw.FPDF_PAGEOBJ_IMAGE:
            if rect.area > width * height * 0.78:
                has_flattened_page = True
            else:
                actions.append(
                    ModelAction(
                        type="zoom_region",
                        purpose="Show embedded visual",
                        target_text=None,
                        x=rect.x,
                        y=rect.y,
                        width=rect.width,
                        height=rect.height,
                    )
                )
    if has_flattened_page:
        # A single raster covering most of the page hides its internal elements from
        # PDF object geometry. The model may propose crops, but they need visual QA.
        limited = True
    paths = [
        rect for kind, rect in objects if kind in {raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING}
    ]
    diagonal = math.hypot(width, height)
    tolerance = max(2.0, diagonal * 0.004)
    cell_size = max(16.0, tolerance * 4)
    page_area = width * height
    parents = list(range(len(paths)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    spatial: dict[tuple[int, int], list[int]] = {}
    for index, rect in enumerate(paths):
        # Large full-page paths are usually backgrounds or clipping shapes. Avoid
        # merging them with every nearby object into an unusable page-sized target.
        if rect.area > page_area * 0.20:
            continue
        left = math.floor((rect.x - tolerance) / cell_size)
        right = math.floor((rect.right + tolerance) / cell_size)
        top = math.floor((rect.y - tolerance) / cell_size)
        bottom = math.floor((rect.bottom + tolerance) / cell_size)
        cells = [
            (cell_x, cell_y)
            for cell_x in range(left, right + 1)
            for cell_y in range(top, bottom + 1)
        ]
        if len(cells) > 64:
            limited = True
            continue
        adjacent: set[int] = set()
        for cell in cells:
            adjacent.update(spatial.get(cell, ()))
        for other_index in adjacent:
            other = paths[other_index]
            dx = max(0.0, max(rect.x - other.right, other.x - rect.right))
            dy = max(0.0, max(rect.y - other.bottom, other.y - rect.bottom))
            if math.hypot(dx, dy) <= tolerance:
                first, second = root(index), root(other_index)
                if first != second:
                    parents[second] = first
        for cell in cells:
            spatial.setdefault(cell, []).append(index)

    groups: dict[int, list[Rect]] = {}
    for index, rect in enumerate(paths):
        groups.setdefault(root(index), []).append(rect)
    for group in groups.values():
        if len(group) < 3:
            continue
        cluster_rect = _union(group)
        if cluster_rect is None:
            limited = True
            continue
        if not page_area * 0.00002 <= cluster_rect.area <= page_area * 0.65:
            continue
        actions.append(
            ModelAction(
                type="zoom_region",
                purpose="Show grouped vector graphic",
                target_text=None,
                x=cluster_rect.x,
                y=cluster_rect.y,
                width=cluster_rect.width,
                height=cluster_rect.height,
            )
        )
        if len(actions) >= max_actions:
            limited = True
            break
    if len(actions) > max_actions:
        actions = actions[:max_actions]
        limited = True
    return actions, limited


def _intersects(a: Rect, b: Rect) -> float:
    width = max(0.0, min(a.right, b.right) - max(a.x, b.x))
    height = max(0.0, min(a.bottom, b.bottom) - max(a.y, b.y))
    return width * height


def _name_labeled_visuals(
    visuals: list[ModelAction], candidates: Iterable[TextCandidate], width: int, height: int
) -> list[ModelAction]:
    """Use an unambiguous, short caption directly above or below one visual.

    Geometry alone cannot identify an unlabeled image. Leave ambiguous cases neutral
    rather than attaching a neighboring caption to the wrong visual.
    """
    labels = [
        candidate
        for candidate in candidates
        if candidate.kind in {"heading", "paragraph"}
        and len(candidate.text.strip()) <= 80
        and 0 < len(candidate.text.split()) <= 8
        and "\n" not in candidate.text
    ]
    matches: dict[int, list[int]] = {}
    for index, visual in enumerate(visuals):
        rect = Rect(visual.x, visual.y, visual.width, visual.height)
        for label_index, label in enumerate(labels):
            caption = Rect(**label.region.model_dump())
            gap = max(0.0, max(rect.y - caption.bottom, caption.y - rect.bottom))
            horizontal = max(0.0, min(rect.right, caption.right) - max(rect.x, caption.x))
            if (
                horizontal >= caption.width * 0.8
                and gap <= min(height * 0.06, max(24.0, caption.height * 2))
                and caption.width <= rect.width * 1.15
                and (caption.bottom <= rect.y or caption.y >= rect.bottom)
            ):
                matches.setdefault(index, []).append(label_index)
    result = list(visuals)
    for index, choices in matches.items():
        if len(choices) != 1:
            continue
        label_index = choices[0]
        if sum(label_index in other for other in matches.values()) != 1:
            continue
        result[index] = result[index].model_copy(
            update={"purpose": f"Zoom in on {labels[label_index].text.strip()}"}
        )
    return result


def _rect_iou(a: Rect, b: Rect) -> float:
    overlap = _intersects(a, b)
    union = a.area + b.area - overlap
    return overlap / union if union > 0 else 0.0


def _snap_object(
    hint: Rect,
    objects: list[tuple[int, Rect]],
    width: int,
    height: int,
    tagged_objects: list[tuple[int, Rect]] | None = None,
) -> Rect | None:
    if tagged_objects:
        tagged_match = _snap_object_from_objects(hint, tagged_objects, width, height)
        if tagged_match is not None:
            return tagged_match
    return _snap_object_from_objects(hint, objects, width, height)


def _ground_object_target(
    hint: Rect,
    objects: list[tuple[int, Rect]],
    width: int,
    height: int,
    tagged_objects: list[tuple[int, Rect]] | None = None,
) -> tuple[Rect, bool] | None:
    """Snap whole-object targets; preserve internal image crops as QA-only candidates."""
    image_kind = raw.FPDF_PAGEOBJ_IMAGE
    all_containing = [
        rect
        for kind, rect in objects
        if kind == image_kind
        and rect.area > hint.area
        and _intersects(hint, rect) / hint.area >= 0.90
    ]
    tagged_containing = [
        rect
        for kind, rect in (tagged_objects or [])
        if kind == image_kind
        and rect.area > hint.area
        and _intersects(hint, rect) / hint.area >= 0.90
    ]
    # Tags are an optional disambiguation hint, never assumed to enumerate all page
    # objects. Fall back to the complete geometry inventory when tags are incomplete.
    containing = tagged_containing if len(tagged_containing) == 1 else all_containing
    if len(containing) == 1:
        image = containing[0]
        # A region that closely describes the complete source image is grounded by its
        # actual object bounds. A smaller crop is only a proposal: pixels within a
        # flattened image have no PDF object geometry, so keep it non-usable pending #50.
        if _intersects(hint, image) / image.area >= 0.90:
            if image.area > width * height * 0.78:
                return None
            return image, False
        return hint, True
    if len(containing) > 1:
        return None
    snapped = _snap_object(hint, objects, width, height, tagged_objects)
    if snapped is None:
        return None
    return snapped, False


def _snap_object_from_objects(
    hint: Rect, objects: list[tuple[int, Rect]], width: int, height: int
) -> Rect | None:
    page_area = width * height
    images = [
        rect
        for kind, rect in objects
        if kind == raw.FPDF_PAGEOBJ_IMAGE and rect.area <= page_area * 0.78
    ]
    ranked = sorted(
        ((_intersects(hint, rect) / rect.area, rect) for rect in images if rect.area > 0),
        key=lambda item: item[0],
        reverse=True,
    )
    if (
        ranked
        and ranked[0][0] >= 0.25
        and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.12)
    ):
        return ranked[0][1]
    if len(ranked) > 1 and ranked[0][0] >= 0.25:
        return None

    # Vector charts/diagrams contain many PDF paths rather than a single image. Keep
    # only spatially connected source objects that the coarse hint actually touches.
    paths = [
        rect for kind, rect in objects if kind in {raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING}
    ]
    touched = [rect for rect in paths if _intersects(hint, rect) / rect.area >= 0.35]
    if len(touched) < 3 or len(touched) > 250:
        return None
    diagonal = math.hypot(width, height)
    hx, hy = hint.center
    groups: list[list[Rect]] = []
    remaining = set(range(len(touched)))
    while remaining:
        seed = remaining.pop()
        group, frontier = {seed}, [seed]
        while frontier:
            current = frontier.pop()
            a = touched[current]
            for candidate in tuple(remaining):
                b = touched[candidate]
                dx = max(0.0, max(a.x - b.right, b.x - a.right))
                dy = max(0.0, max(a.y - b.bottom, b.y - a.bottom))
                if math.hypot(dx, dy) <= max(10.0, diagonal * 0.018):
                    remaining.remove(candidate)
                    group.add(candidate)
                    frontier.append(candidate)
        if len(group) >= 3:
            groups.append([touched[index] for index in group])
    ranked_groups: list[tuple[float, Rect]] = []
    for rect_group in groups:
        merged_rect = _union(rect_group)
        if merged_rect is not None:
            ranked_groups.append(
                (
                    math.hypot(merged_rect.center[0] - hx, merged_rect.center[1] - hy),
                    merged_rect,
                )
            )
    ranked_groups.sort(key=lambda item: item[0])
    if not ranked_groups or ranked_groups[0][0] > diagonal * 0.08:
        return None
    if len(ranked_groups) > 1 and ranked_groups[1][0] - ranked_groups[0][0] < diagonal * 0.025:
        return None
    region = ranked_groups[0][1]
    if region.area > width * height * 0.65:
        return None
    return region


def ground_actions(
    content: bytes,
    extraction: Extraction,
    manifest: Manifest,
    output: ModelOutput,
    *,
    page_number: int | None = None,
) -> ModelOutput:
    """Replace untrusted coordinates with exact source geometry, dropping ambiguity."""
    if hashlib.sha256(content).hexdigest() != extraction.source_sha256:
        raise ExtractionError("source_mismatch")
    if (
        not 1 <= len(extraction.slides) <= 100
        or len(output.slides) != len(extraction.slides)
        or len(manifest.slides) != len(extraction.slides)
        or [slide.number for slide in output.slides] != list(range(1, len(extraction.slides) + 1))
    ):
        raise ExtractionError("grounding_page_limit")
    if page_number is not None and not 1 <= page_number <= len(extraction.slides):
        raise ExtractionError("grounding_page_limit")
    grounded: list[ModelSlide] = []
    coverage_limited = output.action_limit_reached
    ocr_cache: dict[int, list[OcrWord]] = {}
    ocr_pages = 0
    total_chars = 0

    try:
        with pdfium.PdfDocument(content) as document:
            if len(document) != len(extraction.slides):
                raise ExtractionError("page_count_mismatch")
            if page_number is not None:
                # Paging must retain the original whole-document text budget.
                characters = 0
                for index in range(len(document)):
                    with (
                        closing(document[index]) as budget_page,
                        closing(budget_page.get_textpage()) as budget_text,
                    ):
                        characters += budget_text.count_chars()
                        if characters > MAX_TEXT_CHARACTERS:
                            raise ExtractionError("grounding_text_limit")
            for page_index, (_slide, generated) in enumerate(
                zip(extraction.slides, output.slides, strict=True)
            ):
                if page_number is not None and page_index + 1 != page_number:
                    continue
                page_actions: list[ModelAction] = []
                width, height = (
                    manifest.slides[page_index].source.width,
                    manifest.slides[page_index].source.height,
                )
                with (
                    closing(document[page_index]) as page,
                    closing(page.get_textpage()) as textpage,
                ):
                    total_chars += textpage.count_chars()
                    if total_chars > MAX_TEXT_CHARACTERS:
                        raise ExtractionError("grounding_text_limit")
                    text = textpage.get_text_bounded()
                    if len(text) > MAX_TEXT_CHARACTERS:
                        raise ExtractionError("grounding_text_limit")
                    # PDFium's transform includes crop, rotation and display origin. Its
                    # 144-dpi bitmap dimensions must match the persisted action plane.
                    with closing(
                        page.render(
                            scale=2,
                            may_draw_forms=False,
                            force_bitmap_format=raw.FPDFBitmap_BGRA,
                        )
                    ) as bitmap:
                        if (bitmap.width, bitmap.height) != (width, height):
                            raise ExtractionError("page_geometry_mismatch")
                        converter = bitmap.get_posconv(page)
                        objects, tagged_objects = _object_rects(page, converter, width, height)
                        if (
                            sum(1 for _ in islice(page.get_objects(), MAX_PAGE_OBJECTS))
                            >= MAX_PAGE_OBJECTS
                        ):
                            coverage_limited = True
                        inventory_actions: list[ModelAction] = []
                        if output.source_inventory_enabled:
                            inventory_actions, inventory_limited = _source_visual_inventory_actions(
                                objects,
                                width,
                                height,
                                max_actions=max(
                                    1,
                                    min(
                                        MAX_AUTO_ACTIONS_PER_PAGE,
                                        math.ceil(
                                            MAX_AUTO_ACTIONS_PER_DECK / len(extraction.slides)
                                        ),
                                    ),
                                ),
                            )
                            coverage_limited = coverage_limited or inventory_limited
                        candidate_targets = {}
                        entity_actions: list[ModelAction] = []
                        if output.source_inventory_enabled or any(
                            action.target_id is not None for action in generated.actions
                        ):
                            from buddy_api.analysis.text_candidates import candidate_page

                            omitted = [False]
                            candidates = candidate_page(
                                page,
                                page_index + 1,
                                extraction.source_sha256,
                                omitted=omitted,
                            )
                            coverage_limited = coverage_limited or omitted[0]
                            candidate_targets = {item.id: item for item in candidates}
                        if output.source_inventory_enabled:
                            inventory_actions = _name_labeled_visuals(
                                inventory_actions, candidates, width, height
                            )
                            generated_by_id = {
                                action.target_id: action
                                for action in generated.actions
                                if action.target_id in candidate_targets
                            }
                            generated_by_text = {
                                action.target_text: action.purpose
                                for action in generated.actions
                                if action.target_text
                            }
                            entity_actions = [
                                _entity_action(
                                    candidate,
                                    generated_by_id[candidate.id].purpose
                                    if candidate.id in generated_by_id
                                    else generated_by_text.get(candidate.text),
                                )
                                for candidate in candidates
                            ]
                        # Source text entities are exhaustive for selectable PDF text.
                        # Keep model text targets only when they cannot be assigned to an
                        # extracted entity (for example, OCR text baked into a photograph).
                        semantic_actions = tuple(
                            action
                            for action in generated.actions
                            if not (
                                output.source_inventory_enabled
                                and action.type == "highlight_region"
                                and _target_is_covered_by_entity(
                                    action.target_text, candidate_targets.values()
                                )
                            )
                        )
                        proposed_actions = (*semantic_actions, *entity_actions, *inventory_actions)
                        source_text_targets = {
                            action.target_id: action
                            for action in inventory_actions
                            if action.target_id is not None
                        }
                        for action in proposed_actions:
                            if not _target_kind_is_consistent(action):
                                # These proposals are removed before analysis persistence;
                                # Review never receives a rejected line-fragment action.
                                continue
                            hint = _hint(action, width, height)
                            if hint is None:
                                continue
                            rect: Rect | None = None
                            method: GroundingMethod = "pdf_glyphs"
                            if action.target_id is not None:
                                source_target = source_text_targets.get(action.target_id)
                                if source_target is not None:
                                    if (
                                        action.type != "highlight_region"
                                        or action.target_text != source_target.target_text
                                    ):
                                        continue
                                    target_rect = Rect(
                                        source_target.x,
                                        source_target.y,
                                        source_target.width,
                                        source_target.height,
                                    )
                                else:
                                    target = candidate_targets.get(action.target_id)
                                    if (
                                        target is None
                                        or action.type != "highlight_region"
                                        or action.target_text != target.text
                                    ):
                                        continue
                                    target_rect = Rect(**target.region.model_dump())
                                # Keep the established trace method identifier so an
                                # older analysis reader can validate this new text
                                # entity geometry during staged worker rollout.
                                method = "pdf_candidate_line"
                                rect = _padded(target_rect, width, height, zoom=False)
                            elif action.target_text:
                                allow_multiline = action.target_kind in {
                                    "key_sentence",
                                    "bullet",
                                    "paragraph",
                                    "table_row",
                                }
                                matches = _matches_text(
                                    page,
                                    textpage,
                                    action.target_text,
                                    width,
                                    height,
                                    converter,
                                    allow_multiline=allow_multiline,
                                )
                                if not matches and not allow_multiline:
                                    method = "pdf_words"
                                    matches = _matches_text_words(
                                        page,
                                        textpage,
                                        action.target_text,
                                        width,
                                        height,
                                        converter,
                                    )
                                if not matches:
                                    method = "ocr_words"
                                    if page_index not in ocr_cache and ocr_pages < MAX_OCR_PAGES:
                                        ocr_cache[page_index] = _ocr_words(page, width, height)
                                        ocr_pages += 1
                                    matches = _match_ocr(
                                        ocr_cache.get(page_index, []),
                                        action.target_text,
                                        allow_multiline=allow_multiline,
                                    )
                                rect = _choose_match(matches, hint, width, height)
                                if rect is not None:
                                    rect = _padded(
                                        rect,
                                        width,
                                        height,
                                        zoom=action.type == "zoom_region",
                                    )
                            elif action.type == "zoom_region":
                                grounded_target = _ground_object_target(
                                    hint, objects, width, height, tagged_objects=tagged_objects
                                )
                                if grounded_target is not None:
                                    rect, qa_pending = grounded_target
                                    method = "visual_hint" if qa_pending else "pdf_visual_geometry"
                                    if qa_pending:
                                        action = action.model_copy(
                                            update={"visual_qa_pending": True}
                                        )
                            if rect is not None and any(
                                existing.type == action.type
                                and _rect_iou(
                                    Rect(
                                        existing.x,
                                        existing.y,
                                        existing.width,
                                        existing.height,
                                    ),
                                    rect,
                                )
                                >= 0.90
                                for existing in page_actions
                            ):
                                continue
                            if rect is not None:
                                page_actions.append(
                                    action.model_copy(
                                        update={
                                            "x": rect.x,
                                            "y": rect.y,
                                            "width": rect.width,
                                            "height": rect.height,
                                            "grounding_trace": GroundingTrace(
                                                method=method,
                                                target_text=_trace_text_excerpt(action.target_text),
                                                target_id=action.target_id,
                                                model_region=Region(
                                                    x=action.x,
                                                    y=action.y,
                                                    width=action.width,
                                                    height=action.height,
                                                ),
                                                resolved_region=Region(
                                                    x=rect.x,
                                                    y=rect.y,
                                                    width=rect.width,
                                                    height=rect.height,
                                                ),
                                            ),
                                        }
                                    )
                                )
                grounded.append(generated.model_copy(update={"actions": tuple(page_actions)}))
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("pdf_action_grounding_failed") from None
    return limit_grounded_actions(
        output.model_copy(
            update={"slides": tuple(grounded), "action_limit_reached": coverage_limited}
        )
    )


def limit_grounded_actions(output: ModelOutput) -> ModelOutput:
    """Apply the same fair deck-wide cap after whole-deck or checkpointed grounding."""
    grounded = list(output.slides)
    coverage_limited = output.action_limit_reached
    total_actions = sum(len(slide.actions) for slide in grounded)
    if total_actions > MAX_GENERATED_ACTIONS_PER_DECK:
        coverage_limited = True
        # Fairly retain candidates across pages instead of letting an early dense page
        # consume the complete deck budget.
        retained: list[list[ModelAction]] = [[] for _ in grounded]
        retained_count = 0
        for action_index in range(max(len(slide.actions) for slide in grounded)):
            for slide_index, slide in enumerate(grounded):
                if (
                    action_index < len(slide.actions)
                    and retained_count < MAX_GENERATED_ACTIONS_PER_DECK
                ):
                    retained[slide_index].append(slide.actions[action_index])
                    retained_count += 1
        grounded = [
            slide.model_copy(update={"actions": tuple(actions)})
            for slide, actions in zip(grounded, retained, strict=True)
        ]
    return output.model_copy(
        update={"slides": tuple(grounded), "action_limit_reached": coverage_limited}
    )
