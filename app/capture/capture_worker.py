"""Background caption-monitoring thread.

Owns the capture source, feeds the CaptionBuffer and reports status through
plain callbacks (the GUI layer wraps them in Qt signals). Handles: Chrome
closing, Meet reloads, captions switched off, window changes, accessibility
-> OCR fallback in "auto" mode, pause/resume and clean shutdown.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from app.capture.base import CaptionSource, CaptureResult, CaptureUnavailable
from app.capture.caption_buffer import CaptionBlock, CaptionBuffer, drop_seen_captions
from app.capture.chrome_detector import describe_window, is_window_alive, pick_window
from app.config.settings import Settings
from app.utils.performance import PerfTracker

log = logging.getLogger(__name__)


@dataclass
class CaptureStatus:
    state: str               # "searching" | "monitoring" | "receiving" | "paused" | "error" | "stopped"
    method: str              # "Windows Accessibility" | "OCR Fallback" | "Simulated captions"
    message: str
    window_title: str = ""
    receiving: bool = False  # caption text actually read within the last few seconds


class CaptureWorker(threading.Thread):
    RECEIVING_WINDOW_S = 6.0

    def __init__(
        self,
        settings: Settings,
        buffer: CaptionBuffer,
        perf: PerfTracker,
        on_status: Callable[[CaptureStatus], None],
        on_buffer_changed: Callable[[], None] | None = None,
        source_factory: Callable[[str], CaptionSource] | None = None,
        simulate: bool = False,
    ):
        super().__init__(name="CaptureWorker", daemon=True)
        self.settings = settings
        self.buffer = buffer
        self.perf = perf
        self._on_status = on_status
        self._on_buffer_changed = on_buffer_changed or (lambda: None)
        self._source_factory = source_factory
        self._simulate = simulate
        self._stop_event = threading.Event()
        self._paused = threading.Event()
        self._reconfigure = threading.Event()
        self._hwnd = 0
        self._source: CaptionSource | None = None
        self._method = ""
        self._last_status: tuple | None = None
        self._mode_started = 0.0
        self._last_text_at = 0.0
        self._last_ax_retry = 0.0
        # Everything Meet's caption area showed at the last read that had captions. Replaced as a
        # whole (atomic assignment), so the GUI thread can read it without a lock.
        self.last_page_blocks: list = []
        # The same captions as on-screen lines [(speaker, text)], or None when the source cannot tell.
        self.last_screen_lines: list | None = None
        # forget_captions(): text of the previous interview that is still on screen is skipped.
        self._data_lock = threading.Lock()
        self._on_screen: tuple[list, list] = ([], [])        # last read, unfiltered: (blocks, lines)
        self._old_captions: tuple[list, list] | None = None  # what was on screen when told to forget

    # ---------------------------------------------------------- control API
    def stop(self) -> None:
        self._stop_event.set()

    def set_paused(self, paused: bool) -> None:
        (self._paused.set if paused else self._paused.clear)()
        self._emit(force=True)

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def forget_captions(self) -> None:
        """New interview: drop every caption so far, including the ones still shown on screen."""
        with self._data_lock:
            self._old_captions = self._on_screen
            self.last_page_blocks = []
            self.last_screen_lines = None
            self.buffer.clear()

    def reconfigure(self, settings: Settings) -> None:
        """Apply new settings (window, mode, interval...) from the GUI thread."""
        self.settings = settings
        self._reconfigure.set()

    def current_hwnd(self) -> int:
        return self._hwnd

    # ------------------------------------------------------------- internals
    def _emit(self, state: str = "", message: str = "", force: bool = False) -> None:
        receiving = (time.monotonic() - self._last_text_at) < self.RECEIVING_WINDOW_S if self._last_text_at else False
        if self.paused and state != "stopped":
            state, message = "paused", "Caption monitoring paused"
        state = state or (self._last_status[0] if self._last_status else "searching")
        title = ""
        if self._hwnd and not self._simulate:
            w = describe_window(self._hwnd)
            title = w.title if w else ""
        key = (state, self._method, message, title, receiving)
        if force or key != self._last_status:
            self._last_status = key
            try:
                self._on_status(CaptureStatus(state, self._method or "–", message, title, receiving))
            except Exception:
                log.exception("status callback failed")

    def _hwnd_provider(self) -> int:
        return self._hwnd

    def _make_source(self, method: str) -> CaptionSource:
        if self._source_factory:
            return self._source_factory(method)
        s = self.settings
        if method == "simulated":
            from app.capture.simulated_capture import SimulatedCaptionSource
            return SimulatedCaptionSource()
        if method == "livecaptions":
            from app.capture.livecaptions_capture import LiveCaptionsSource
            return LiveCaptionsSource()
        if method == "accessibility":
            from app.capture.accessibility_capture import AccessibilityCaptionSource
            return AccessibilityCaptionSource(self._hwnd_provider, s.caption_region_names, s.caption_ignore_strings,
                                              class_hints=s.caption_class_hints)
        from app.capture.ocr_capture import OcrCaptionSource
        return OcrCaptionSource(self._hwnd_provider, lambda: self.settings.ocr_region, s.ocr_language,
                                s.ocr_capture_method, s.ocr_speaker_heuristic, s.caption_ignore_strings)

    def _switch_source(self, method: str) -> None:
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
        self._source = None
        try:
            src = self._make_source(method)
            src.open()
            self._source = src
            self._method = src.method_name
            self._mode_started = time.monotonic()
            log.info("Capture method: %s", self._method)
        except CaptureUnavailable as exc:
            self._method = method
            self._emit("error", str(exc))
            log.warning("Capture method %s unavailable: %s", method, exc)
        except Exception as exc:
            self._method = method
            self._emit("error", f"Could not start {method} capture: {exc}")
            log.exception("Capture source failed to open")

    def _initial_method(self) -> str:
        if self._simulate:
            return "simulated"
        if self.settings.capture_mode == "livecaptions":
            return "livecaptions"
        return "ocr" if self.settings.capture_mode == "ocr" else "accessibility"

    def _ensure_window(self) -> bool:
        if self._simulate or self.settings.capture_mode == "livecaptions":
            return True  # Live Captions finds its own window; no Chrome meeting window needed
        if self._hwnd and is_window_alive(self._hwnd):
            return True
        if self._hwnd:
            log.info("Chrome window closed or gone; searching for a Meet window")
            self._hwnd = 0
        w = pick_window(self.settings.window_hwnd)
        if w:
            self._hwnd = w.hwnd
            log.info("Monitoring Chrome window hwnd=%s", w.hwnd)
            if hasattr(self._source, "reset"):
                self._source.reset()
            return True
        return False

    def _update_known_speakers(self) -> None:
        if self._source is None or not hasattr(self._source, "known_speakers"):
            return
        names = list(self.settings.self_speaker_names)
        for p in self.buffer.paragraphs()[-12:]:
            if p.speaker and p.speaker not in names:
                names.append(p.speaker)
        self._source.known_speakers = names

    def _handle_result(self, res: CaptureResult) -> None:
        self.perf.record(PerfTracker.CAPTURE, res.capture_ms)
        if res.ocr_ms is not None:
            self.perf.record(PerfTracker.OCR, res.ocr_ms)
        with self._data_lock:
            blocks, lines = self._new_captions(res)
            if blocks:
                self.last_page_blocks = blocks
                self.last_screen_lines = lines
                self._last_text_at = time.monotonic()
                changed = self.buffer.update(blocks)
            else:
                changed = self.buffer.tick()
        if changed:
            if blocks:
                self._update_known_speakers()
            self._on_buffer_changed()
        if blocks:
            self._emit("receiving", res.message)
        elif res.source_ok:
            self._emit("monitoring", res.message)
        else:
            self._emit("searching", res.message)

    def _new_captions(self, res: CaptureResult) -> tuple[list, list | None]:
        """Blocks and screen lines of a read, without text left over from the previous interview."""
        blocks, lines = list(res.blocks), res.screen_lines
        if not blocks:
            return [], None
        shown = [(b.speaker, b.text) for b in blocks]
        self._on_screen = (shown, list(lines or []))
        if self._old_captions is None:
            return blocks, lines
        old_blocks, old_lines = self._old_captions
        fresh = drop_seen_captions(old_blocks, shown)
        if fresh == shown:
            self._old_captions = None  # the old text is gone from the screen
            return blocks, lines
        if lines:
            lines = [ln for ln in drop_seen_captions(old_lines, lines) if ln[1].strip()] or None
        return [CaptionBlock(text, speaker) for speaker, text in fresh], lines

    def _maybe_auto_fallback(self, res: CaptureResult) -> None:
        if self._simulate or self.settings.capture_mode != "auto":
            return
        now = time.monotonic()
        if self._method == "Windows Accessibility":
            # Only a page Chrome does not expose justifies OCR. If the page is readable but the
            # caption area is missing (captions off, Meet settings open), OCR would only photograph
            # whatever is on screen there - seen in a real call: settings dialog text, tooltips.
            if res.captions_visible or res.source_ok:
                self._mode_started = now
            elif now - self._mode_started > self.settings.auto_fallback_after_s and self._hwnd:
                if not self.settings.ocr_region.calibrated:
                    self._emit("searching", "Chrome is not exposing the page and the OCR area is not "
                                            "calibrated. Enable chrome://accessibility, or calibrate OCR "
                                            "in Settings → Capture.")
                    return
                log.info("Chrome page not exposed to accessibility; falling back to OCR")
                self._switch_source("ocr")
                self._last_ax_retry = now
        elif self._method == "OCR Fallback" and now - self._last_ax_retry > 30:
            # Periodically check whether accessibility became available (cheap probe)
            self._last_ax_retry = now
            try:
                from app.capture.accessibility_capture import AccessibilityCaptionSource
                probe = AccessibilityCaptionSource(self._hwnd_provider, self.settings.caption_region_names,
                                                   self.settings.caption_ignore_strings, refind_interval_s=0,
                                                   class_hints=self.settings.caption_class_hints)
                probe.open()
                if probe.read().captions_visible:
                    log.info("Accessibility captions available again; leaving OCR fallback")
                    self.buffer.clear()  # OCR text is less reliable; don't let it outrank real captions
                    self._on_buffer_changed()
                    if self._source is not None:
                        self._source.close()
                    self._source = probe
                    self._method = probe.method_name
                    self._mode_started = now
            except Exception as exc:
                log.debug("accessibility probe failed: %s", exc)

    def run(self) -> None:
        com_ctx = None
        try:
            if not self._simulate:
                try:
                    import uiautomation as auto
                    com_ctx = auto.UIAutomationInitializerInThread()
                except Exception as exc:
                    log.warning("UI Automation unavailable in worker: %s", exc)
            self._switch_source(self._initial_method())
            backoff = 0.0
            while not self._stop_event.is_set():
                interval = self.settings.capture_interval_ms / 1000.0
                if self._reconfigure.is_set():
                    self._reconfigure.clear()
                    self._hwnd = 0
                    self._switch_source(self._initial_method())
                if self.paused:
                    self._emit(force=False)
                    self._stop_event.wait(0.25)
                    continue
                if not self._ensure_window():
                    self._emit("searching", "No Google Meet or Zoom meeting found in Chrome. Open the meeting "
                                            "in Chrome, or pick the window in Settings.")
                    self._stop_event.wait(1.0)
                    continue
                if self._source is None:
                    self._stop_event.wait(2.0)
                    self._switch_source(self._initial_method())
                    continue
                t0 = time.perf_counter()
                try:
                    res = self._source.read()
                    backoff = 0.0
                except CaptureUnavailable as exc:
                    self._emit("error", str(exc))
                    backoff = min(5.0, backoff + 1.0)
                    self._stop_event.wait(backoff)
                    continue
                except Exception as exc:
                    log.warning("Capture read failed: %s", type(exc).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
                    self._emit("error", f"Capture error: {type(exc).__name__} — retrying")
                    backoff = min(5.0, backoff + 0.5)
                    self._stop_event.wait(backoff)
                    continue
                self._handle_result(res)
                self._maybe_auto_fallback(res)
                spent = time.perf_counter() - t0
                self._stop_event.wait(max(0.01, interval - spent))
        finally:
            if self._source is not None:
                try:
                    self._source.close()
                except Exception:
                    pass
            if com_ctx is not None:
                try:
                    com_ctx.__exit__(None, None, None)
                except Exception:
                    pass
            self._emit("stopped", "Capture stopped", force=True)
