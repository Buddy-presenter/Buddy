"""Private subprocess PDFium entry point. Never initialize forms or execute PDF actions."""

import json
import math
import sys
import time
from contextlib import closing
from pathlib import Path


def main() -> int:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]
    import pypdfium2.raw as raw  # type: ignore[import-untyped]

    folder = Path(sys.argv[-1])
    try:
        request = json.loads((folder / "request.json").read_text())
        with pdfium.PdfDocument(folder / "source.pdf") as document:
            if raw.FPDF_GetSecurityHandlerRevision(document) != -1:
                raise ValueError
            if not 1 <= len(document) <= 500:
                raise ValueError
            sizes = []
            extract_titles = request.get("extract_titles") is True
            titles = []
            title_deadline = time.monotonic() + 2.0 if extract_titles else 0.0
            for index in range(len(document)):
                size = document.get_page_size(index)
                if not all(math.isfinite(v) and 0.5 <= v <= 4096 for v in size):
                    raise ValueError
                width, height = (math.ceil(v * 2) for v in size)
                if width * height > 16_777_216:
                    raise ValueError
                sizes.append([width, height])
                if extract_titles:
                    title = None
                    try:
                        if time.monotonic() >= title_deadline:
                            raise TimeoutError
                        with closing(document[index]) as title_page:
                            with closing(title_page.get_textpage()) as text_page:
                                left, bottom, right, top = title_page.get_bbox()
                                title_area = text_page.get_text_bounded(
                                    left=left,
                                    bottom=bottom + (top - bottom) * 0.4,
                                    right=right,
                                    top=top,
                                )
                                lines = [
                                    " ".join(line.split())
                                    for line in title_area.splitlines()
                                    if line.strip()
                                ]
                            if lines and len(lines[0]) <= 240:
                                title = lines[0]
                    except Exception:
                        # Text can be absent (for example, image-only slides). Rendering
                        # must continue to work even when optional title extraction fails.
                        title = None
                    titles.append(title)
            index = request.get("index", 0)
            width, height = sizes[index]
            # PDFium applies crop/rotation while painting. Fixed 144 dpi keeps
            # the same canonical plane as backend PDF extraction.
            with (
                closing(document[index]) as page,
                closing(
                    page.render(
                        scale=2, may_draw_forms=False, force_bitmap_format=raw.FPDFBitmap_BGRA
                    )
                ) as bitmap,
            ):
                if bitmap.width * bitmap.height > 16_777_216:
                    raise ValueError
                (folder / "pixels.bin").write_bytes(bytes(bitmap.buffer))
                metadata = {
                    "sizes": sizes,
                    "width": bitmap.width,
                    "height": bitmap.height,
                    "stride": bitmap.stride,
                }
                if extract_titles:
                    metadata["titles"] = titles
                (folder / "result.json").write_text(json.dumps(metadata))
        return 0
    except Exception:
        # No parser messages or document content in diagnostics.
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
