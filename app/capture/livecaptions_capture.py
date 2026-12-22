"""Caption source: Windows 11 Live Captions (LiveCaptions.exe, Win + Ctrl + L).

Live Captions transcribes the PC's audio on the device, so it works with any
meeting app (Meet, Zoom desktop, Teams...) and needs no Chrome setting. Its
window exposes the text through UI Automation (verified on Windows 11 23H2):

* ``ReadyToCaptionTextBlock`` – "Ready to caption in English (United States)" while idle
* ``CaptionsTextBlock``       – the rolling caption text while someone speaks

There are no speaker names. Only the PC's sound is transcribed unless
"Include microphone audio" is enabled in Live Captions.

The text block supports TextPattern with one rectangle per wrapped line, so the
on-screen lines are read exactly (verified on a real PC: 6 rows read in ~2 ms).
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import time
from typing import Callable

from app.capture.base import CaptionSource, CaptureResult, CaptureUnavailable
from app.capture.caption_buffer import CaptionBlock, normalize_text

log = logging.getLogger(__name__)

WINDOW_CLASS = "LiveCaptionsDesktopWindow"
CAPTIONS_ID = "CaptionsTextBlock"
READY_ID = "ReadyToCaptionTextBlock"
UIA_AutomationIdPropertyId = 30011
UIA_TextPatternId = 10014
TreeScope_Descendants = 4


def find_live_captions_window() -> int:
    try:
        return int(ctypes.windll.user32.FindWindowW(WINDOW_CLASS, None) or 0)
    except Exception:
        return 0


def start_live_captions() -> bool:
    """Open Live Captions (same as Win + Ctrl + L). Returns False if it is not available."""
    exe = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "LiveCaptions.exe")
    if not os.path.isfile(exe):
        return False
    if find_live_captions_window():
        return True
    subprocess.Popen([exe])
    return True


def lines_to_block(text: str) -> list[CaptionBlock]:
    t = normalize_text(text.replace("\r", " ").replace("\n", " "))
    return [CaptionBlock(t)] if t else []


class LiveCaptionsSource(CaptionSource):
    method_name = "Windows Live Captions"

    def __init__(self, window_finder: Callable[[], int] = find_live_captions_window,
                 text_reader: Callable[[int], tuple[str | None, str | None]] | None = None,
                 line_reader: Callable[[str], list | None] | None = None):
        self._find_window = window_finder
        self._reader = text_reader  # tests inject (captions_text, ready_text)
        self._line_reader = line_reader or (None if text_reader else self._read_lines_uia)
        self._lines_key: str | None = None
        self._screen_lines: list | None = None
        self._uia = None
        self._hwnd = 0
        self._captions_el = None

    def open(self) -> None:
        if self._reader is not None:
            return
        try:
            import uiautomation as auto  # noqa: F401
            from uiautomation.uiautomation import _AutomationClient
        except Exception as exc:
            raise CaptureUnavailable(f"uiautomation not available: {exc}") from exc
        self._uia = _AutomationClient.instance().IUIAutomation

    def close(self) -> None:
        self._captions_el = None
        self._uia = None

    def _by_id(self, root, automation_id: str):
        cond = self._uia.CreatePropertyCondition(UIA_AutomationIdPropertyId, automation_id)
        el = root.FindFirst(TreeScope_Descendants, cond)
        return el if el else None

    def _read_uia(self, hwnd: int) -> tuple[str | None, str | None]:
        if self._uia is None:
            self.open()
        if hwnd != self._hwnd:
            self._hwnd, self._captions_el = hwnd, None
        if self._captions_el is not None:
            try:
                return self._captions_el.CurrentName or "", None
            except Exception:
                self._captions_el = None  # element gone (captions cleared / window rebuilt)
        root = self._uia.ElementFromHandle(hwnd)
        el = self._by_id(root, CAPTIONS_ID)
        if el is not None:
            self._captions_el = el
            return el.CurrentName or "", None
        ready = self._by_id(root, READY_ID)
        return None, (ready.CurrentName if ready is not None else None)

    def _read_lines_uia(self, text: str) -> list | None:
        """[(None, text)] per caption line as wrapped in the Live Captions window, or None."""
        from app.capture.screen_lines import hit_test_line_starts
        el = self._captions_el
        if el is None:
            return None
        from uiautomation.uiautomation import _AutomationClient
        core = _AutomationClient.instance().UIAutomationCore
        pattern = el.GetCurrentPattern(UIA_TextPatternId)
        if not pattern:
            return None
        tp = pattern.QueryInterface(core.IUIAutomationTextPattern)
        found = hit_test_line_starts(tp, tp.DocumentRange)
        if found is None:
            return None
        full, starts = found
        bounds = starts + [len(full)]
        return [(None, full[a:b]) for a, b in zip(bounds, bounds[1:]) if full[a:b].strip()]

    def read(self) -> CaptureResult:
        t0 = time.perf_counter()
        hwnd = self._find_window()
        if not hwnd:
            return CaptureResult(message="Windows Live Captions is not running — press Win + Ctrl + L "
                                         "(or 'Start Live Captions' in the dashboard).")
        try:
            captions, ready = (self._reader or self._read_uia)(hwnd)
        except Exception as exc:
            log.debug("Live Captions read failed: %s", type(exc).__name__)
            self._captions_el = None
            return CaptureResult(source_ok=True, message="Live Captions window changed; reading again",
                                 capture_ms=(time.perf_counter() - t0) * 1000)
        ms = (time.perf_counter() - t0) * 1000
        if captions is None:
            msg = ready or "Live Captions is open; waiting for speech"
            return CaptureResult(source_ok=True, captions_visible=False, message=msg, capture_ms=ms)
        blocks = lines_to_block(captions)
        # line breaks only change with the text; a failed read (text moving) is retried
        if blocks and self._line_reader is not None \
                and (captions != self._lines_key or self._screen_lines is None):
            self._lines_key = captions
            try:
                self._screen_lines = self._line_reader(captions)
            except Exception as exc:
                log.debug("Live Captions lines unavailable: %s", type(exc).__name__)
                self._screen_lines = None
        return CaptureResult(blocks=blocks, source_ok=True, captions_visible=True,
                             screen_lines=self._screen_lines if blocks else None,
                             message="Reading Live Captions" if blocks else "Live Captions: nobody speaking",
                             capture_ms=ms)
