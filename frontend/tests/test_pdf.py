"""Actual isolated PDF rendering and the existing six-command presentation path."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QInputDialog

from buddy_desktop.pdf_document import open_pdf, render
from buddy_desktop.slide_contract import ContractError, Region

FIXTURE = Path(__file__).resolve().parents[2] / "tests/fixtures/slides/Buddy_PDF_Geometry.pdf"


def test_pdf_renderer_order_rotation_crop_fractional_dimensions_and_pixels():
    manifest, image = open_pdf(FIXTURE)
    assert [(s.width, s.height) for s in manifest.slides] == [(1440, 810), (1000, 600), (1441, 811)]
    assert (image.width(), image.height()) == (1440, 810)
    color = image.pixelColor(200, 500)
    assert color.red() > 200 and 60 < color.green() < 150 and color.blue() < 80
    metadata, rotated = render(manifest.pdf_content, 1)
    assert (rotated.width(), rotated.height()) == (1000, 600)
    assert metadata["sizes"] == [[1440, 810], [1000, 600], [1441, 811]]
    assert open_pdf(FIXTURE)[0].slides[0].slide_id == manifest.slides[0].slide_id


def test_pdf_worker_extracts_top_slide_titles_without_changing_render_metadata(
    tmp_path, monkeypatch
):
    import sys

    from buddy_desktop.pdf_worker import main

    (tmp_path / "source.pdf").write_bytes(FIXTURE.read_bytes())
    (tmp_path / "request.json").write_text(json.dumps({"index": 0, "extract_titles": True}))
    monkeypatch.setattr(sys, "argv", ["pdf_worker", str(tmp_path)])
    assert main() == 0
    metadata = json.loads((tmp_path / "result.json").read_text())
    assert metadata["titles"] == ["Buddy PDF presentation", "Rotated and cropped page", None]
    assert metadata["sizes"] == [[1440, 810], [1000, 600], [1441, 811]]

    (tmp_path / "request.json").write_text(json.dumps({"index": 0}))
    assert main() == 0
    normal_render = json.loads((tmp_path / "result.json").read_text())
    assert "titles" not in normal_render
    assert normal_render["sizes"] == metadata["sizes"]


def test_pdf_title_extraction_failure_falls_back_to_original_render(monkeypatch):
    import buddy_desktop.pdf_document as pdf_document

    calls = []

    def fake_render(_content, _index=0, *, extract_titles=False):
        calls.append(extract_titles)
        if extract_titles:
            raise ContractError("optional title extraction failed")
        return {"sizes": [[2, 2]]}, QImage(2, 2, QImage.Format.Format_ARGB32)

    monkeypatch.setattr(pdf_document, "render", fake_render)
    manifest, _ = pdf_document.open_pdf(b"%PDF-test")
    assert calls == [True, False]
    assert manifest.slide_titles == ()


def test_pdf_navigation_zoom_highlight_reset_and_private_clear(desktop_window, qtbot):
    window = desktop_window()
    window.navigation.setCurrentRow(3)
    page = window.present
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.executor.manifest is not None, page.feedback.text()
    assert page.counter.text() == "Slide 1 of 3"
    manifest = page.executor.manifest
    assert manifest is not None
    assert all(
        page.executor._cache_key(manifest, slide) in page.executor._image_cache
        for slide in manifest.slides
    )
    page.send("zoom_region", {"region": {"x": 96, "y": 410, "width": 480, "height": 240}})
    page.send("highlight_region", {"region": {"x": 100, "y": 450, "width": 100, "height": 40}})
    assert page.surface.highlight == Region(100, 450, 100, 40)
    page.send("next_slide")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.counter.text() == "Slide 2 of 3"
    assert page.surface.highlight is None
    page.send("go_to_slide", {"target_slide_id": page.executor.manifest.slides[2].slide_id})
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.counter.text() == "Slide 3 of 3"
    page.send("previous_slide")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    page.send("reset_view")
    assert page.surface.region == page.surface.slide.full
    window._private_presentation = True
    window._clear_private_pdf()
    assert page.executor.manifest is None and page.surface.slide is None


def test_selected_pdf_destination_is_prefetched_and_reused(desktop_window, qtbot, monkeypatch):
    import buddy_desktop.slide_executor as slide_executor

    window = desktop_window()
    page = window.present
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    manifest = page.executor.manifest
    assert manifest is not None and len(manifest.slides) > 1
    target = manifest.slides[1]
    key = page.executor._cache_key(manifest, target)

    page.executor.prefetch_slide(target.slide_id)
    qtbot.waitUntil(
        lambda: (
            page.executor._prefetch_worker is None
            and page.executor.prefetch_pool.activeThreadCount() == 0
        ),
        timeout=10000,
    )
    assert key in page.executor._image_cache
    assert 0 < page.executor._image_cache_bytes <= slide_executor._IMAGE_CACHE_LIMIT_BYTES

    def unexpected_render(*_args, **_kwargs):
        pytest.fail("accepted navigation should reuse its prefetched page")

    monkeypatch.setattr(slide_executor, "load_image", unexpected_render)
    page.send("go_to_slide", {"target_slide_id": target.slide_id})
    assert page.executor.current_index == 1
    assert page.counter.text() == "Slide 2 of 3"


def test_prefetch_result_is_discarded_after_presentation_is_cleared(
    desktop_window, qtbot, monkeypatch
):
    from threading import Event

    import buddy_desktop.slide_executor as slide_executor

    window = desktop_window()
    page = window.present
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    manifest = page.executor.manifest
    assert manifest is not None and len(manifest.slides) > 1
    # Full-page warmup now caches every eligible page, so clear the cache to
    # make this regression exercise an in-flight lazy prefetch result.
    page.executor._image_cache.clear()
    page.executor._image_cache_bytes = 0
    release = Event()
    original = slide_executor.load_image

    def delayed_render(current_manifest, slide):
        assert release.wait(5)
        return original(current_manifest, slide)

    monkeypatch.setattr(slide_executor, "load_image", delayed_render)
    page.executor.prefetch_slide(manifest.slides[1].slide_id)
    qtbot.waitUntil(lambda: page.executor._prefetch_worker is not None)
    page.executor.clear()
    release.set()
    qtbot.waitUntil(
        lambda: (
            page.executor._prefetch_worker is None
            and page.executor.prefetch_pool.activeThreadCount() == 0
        ),
        timeout=10000,
    )
    assert page.executor.manifest is None
    assert not page.executor._image_cache
    assert page.executor._image_cache_bytes == 0


def test_clearing_saved_pdf_cancels_warmup_and_restores_open_control(
    desktop_window, qtbot, monkeypatch
):
    from threading import Event

    import buddy_desktop.slide_executor as slide_executor

    window = desktop_window()
    page = window.present
    release = Event()
    original = slide_executor.load_image

    def delayed_render(manifest, slide):
        assert release.wait(5)
        return original(manifest, slide)

    monkeypatch.setattr(slide_executor, "load_image", delayed_render)
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(
        lambda: page._pdf_warming and bool(page.executor._warmup_workers), timeout=10000
    )
    assert not page.open_button.isEnabled()

    try:
        window._private_presentation = True
        window._clear_private_pdf()
        assert page.executor.manifest is None
        assert not page._pdf_warming
        assert page.open_button.isEnabled()
        assert not page.pdf_warmup_progress_bar.isVisible()
    finally:
        release.set()

    qtbot.waitUntil(lambda: page.executor.prefetch_pool.activeThreadCount() == 0, timeout=10000)


@pytest.mark.parametrize("content", [b"not a PDF", b"%PDF-1.7\nbroken"])
def test_invalid_pdf_leaves_previous_committed_presentation(desktop_window, qtbot, content):
    page = desktop_window().present
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    previous = page.surface.slide
    page.load_pdf(content)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.surface.slide == previous
    assert page.executor.manifest is not None


def test_pdf_byte_limit():
    with pytest.raises(ContractError):
        render(b"%PDF-" + b" " * (64 * 1024 * 1024))


def test_finished_pdf_worker_before_monitor_attachment_is_accepted(monkeypatch):
    import buddy_desktop.pdf_document as module

    original_popen = module.subprocess.Popen

    def finished_before_return(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        process.wait(timeout=20)
        return process

    def finished(pid):
        raise module.psutil.NoSuchProcess(pid)

    # Make the race deterministic: the subprocess has exited before psutil tries
    # to attach, rather than merely pretending it exited while it may still run.
    monkeypatch.setattr(module.subprocess, "Popen", finished_before_return)
    monkeypatch.setattr(module.psutil, "Process", finished)
    manifest, image = open_pdf(FIXTURE)
    assert len(manifest.slides) == 3 and not image.isNull()


def test_native_fullscreen_navigation_highlight_zoom_and_restore(
    desktop_window, qtbot, monkeypatch
):
    window = desktop_window()
    window.navigation.setCurrentRow(3)
    page = window.present
    assert not page.fullscreen_button.isEnabled()
    page.load_pdf(FIXTURE)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    original_surface = page.surface
    original_index = page.surface_layout.indexOf(original_surface)
    page.fullscreen_button.click()
    full = page.fullscreen
    qtbot.waitUntil(lambda: full.isFullScreen() and QApplication.activeWindow() == full)
    assert full.centralWidget() is original_surface
    assert not full.menuBar().isVisible()
    qtbot.keyClick(full, Qt.Key.Key_Right)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.counter.text() == "Slide 2 of 3"
    monkeypatch.setattr(QInputDialog, "getInt", lambda *args: (3, True))
    qtbot.keyClick(full, Qt.Key.Key_G)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.counter.text() == "Slide 3 of 3"
    qtbot.keyClick(full, Qt.Key.Key_Left)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    qtbot.keyClick(full, Qt.Key.Key_Left)
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    for name, value in {"x": 96, "y": 410, "width": 480, "height": 240}.items():
        page.fields[name].setValue(value)
    qtbot.keyClick(full, Qt.Key.Key_H)
    assert page.surface.highlight == Region(96, 410, 480, 240)
    qtbot.keyClick(full, Qt.Key.Key_Z)
    assert page.surface.region == Region(96, 410, 480, 240)
    qtbot.keyClick(full, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: page.fullscreen is None)
    assert page.surface_layout.indexOf(original_surface) == original_index
    assert page.surface.region == Region(96, 410, 480, 240)
    assert window.isVisible()
    page.enter_fullscreen()
    assert page.fullscreen.isFullScreen()
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert page.fullscreen is None


def test_failed_local_open_does_not_remove_private_account_boundary(desktop_window, qtbot):
    window = desktop_window()
    page = window.present
    page.load_pdf(FIXTURE, deck_id="private-deck", revision="private-v1")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert page.executor.manifest is not None, page.feedback.text()
    assert window._private_presentation
    page.load_pdf(b"not a valid PDF")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    assert window._private_presentation
    window.account.session_changed.emit()
    assert page.executor.manifest is None and page.surface.slide is None


def test_routine_async_account_check_preserves_private_fullscreen(desktop_window, qtbot):
    import time
    from threading import Event
    from types import SimpleNamespace

    from buddy_desktop.auth import Tokens

    window = desktop_window()
    account = window.account
    account.account_id = "same-account"
    account.session = SimpleNamespace(
        tokens=Tokens("access", "refresh", time.monotonic() + 3600),
        cancelled=Event(),
        account=lambda: "same-account",
    )
    account.session_changed.emit()
    window.navigation.setCurrentRow(3)
    page = window.present
    page.load_pdf(FIXTURE, deck_id="private-deck", revision="private-v1")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    page.send("highlight_region", {"region": {"x": 100, "y": 450, "width": 100, "height": 40}})
    page.enter_fullscreen()
    manifest, fullscreen = page.executor.manifest, page.fullscreen
    account.check_session()
    qtbot.waitUntil(lambda: not account.runner.busy)
    assert account.account_id == "same-account"
    assert page.executor.manifest is manifest
    assert page.fullscreen is fullscreen and fullscreen.isFullScreen()
    assert page.surface.highlight == Region(100, 450, 100, 40)
    assert window._private_presentation


@pytest.mark.parametrize("change", ["identity", "backend", "signout", "expired", "session"])
def test_private_presentation_clears_on_access_boundary_change(desktop_window, qtbot, change):
    import time
    from threading import Event
    from types import SimpleNamespace

    from buddy_desktop.auth import Tokens
    from buddy_desktop.config import AppConfig

    window = desktop_window()
    account = window.account
    account.account_id = "owner"
    account.session = SimpleNamespace(
        tokens=Tokens("access", "refresh", time.monotonic() + 3600), cancelled=Event()
    )
    account.session_changed.emit()
    page = window.present
    page.load_pdf(FIXTURE, deck_id="private-deck", revision="private-v1")
    qtbot.waitUntil(lambda: not page.executor.busy, timeout=10000)
    page.enter_fullscreen()
    if change == "backend":
        window.library.configure(AppConfig("https://other.example"))
    else:
        if change == "identity":
            account.account_id = "another-owner"
        elif change == "signout":
            account.session.tokens = None
        elif change == "expired":
            account.session.tokens = Tokens("access", "refresh", time.monotonic() - 1)
        else:
            account.session = SimpleNamespace(
                tokens=Tokens("access", "refresh", time.monotonic() + 3600), cancelled=Event()
            )
        account.session_changed.emit()
    assert page.executor.manifest is None and page.surface.slide is None
    assert page.fullscreen is None
