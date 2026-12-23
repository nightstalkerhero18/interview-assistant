"""Discover the user's existing Chrome windows (no new profile, no automation).

Uses only read-only Win32 calls (EnumWindows, GetWindowText, ...). Chrome is
never activated, moved, minimized or otherwise touched.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
CHROME_CLASS = "Chrome_WidgetWin_1"
CHROME_EXES = {"chrome.exe"}
# "Meet - abc-defg-hij - Google Chrome", "Meet – Project sync – Google Chrome", "Google Meet - ..."
MEET_TITLE_RE = re.compile(r"(^|\s)(google\s+)?meet(\s|$|[-–—:])", re.I)
MEET_CODE_RE = re.compile(r"\b[a-z]{3}-[a-z]{4}-[a-z]{3}\b")
# Zoom web client (app.zoom.us): "Zoom Meeting - Google Chrome", "Zoom Workplace - ...", "Zoom - ..."
ZOOM_TITLE_RE = re.compile(r"(^|\s)zoom(\s|$|[-–—:])", re.I)
PLATFORM_LABELS = {"meet": "Meet", "zoom": "Zoom"}


@dataclass(frozen=True)
class ChromeWindow:
    hwnd: int
    title: str
    pid: int
    exe: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom (physical pixels)
    minimized: bool

    @property
    def platform(self) -> str | None:
        return meeting_platform(self.title)

    @property
    def is_meeting(self) -> bool:
        return self.platform is not None

    @property
    def is_meet(self) -> bool:
        return self.platform == "meet"

    @property
    def label(self) -> str:
        flag = f"★ {PLATFORM_LABELS[self.platform]}" if self.platform else "Chrome"
        return f"[{flag}] {self.title}  (hwnd {self.hwnd})"


def _title_head(title: str) -> str:
    """Page title without the trailing " - Google Chrome"."""
    return re.split(r"\s[-–—]\sGoogle Chrome$", title.strip())[0]


def meeting_platform(title: str) -> str | None:
    """'meet', 'zoom' or None, judged from the active tab's title."""
    head = _title_head(title)
    if not head:
        return None
    if MEET_TITLE_RE.search(head) or MEET_CODE_RE.search(head):
        return "meet"
    if ZOOM_TITLE_RE.search(head):
        return "zoom"
    return None


def looks_like_meet_title(title: str) -> bool:
    return meeting_platform(title) == "meet"


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumWindowsProc, wintypes.LPARAM]
    user32.GetForegroundWindow.restype = wintypes.HWND
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


_exe_cache: dict[int, str] = {}


def _process_exe(pid: int) -> str:
    if pid in _exe_cache:
        return _exe_cache[pid]
    exe = ""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if h:
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    if len(_exe_cache) > 512:
        _exe_cache.clear()
    _exe_cache[pid] = exe
    return exe


def find_render_widget(hwnd: int) -> int:
    """Child HWND hosting the active tab's web content (Chrome_RenderWidgetHostHWND)."""
    if not IS_WINDOWS or not hwnd:
        return 0
    found: list[int] = []

    @EnumWindowsProc
    def _cb(child, _lparam):
        try:
            if _class_name(child) == "Chrome_RenderWidgetHostHWND" and user32.IsWindowVisible(child):
                r = get_window_rect(child)
                if r and r[2] > r[0] and r[3] > r[1]:
                    found.append(child)
        except Exception:
            pass
        return True

    user32.EnumChildWindows(hwnd, _cb, 0)
    return found[0] if found else 0


URL_TIMEOUT_S = 1.5       # a normal read takes 30-150 ms
URL_RETRY_AFTER_S = 10.0  # an unanswered read is given up after this, and a new one is started
CHROME_BUSY_TEXT = "Chrome is not responding. Wait a few seconds and try again; if it keeps happening, restart Chrome."


class ChromeNotResponding(Exception):
    """Chrome did not answer a UI Automation call in time."""


class _UrlRead:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.done = threading.Event()
        self.url = ""


_url_reads: dict[int, _UrlRead] = {}  # hwnd -> read in progress
_url_lock = threading.Lock()


def read_chrome_url(hwnd: int, timeout_s: float = URL_TIMEOUT_S) -> str:
    """Address-bar text of a Chrome window's active tab ("" if it has none).

    UI Automation calls have no usable time limit: in real use one never returned and froze the
    whole app. So the read runs on its own thread; raises ChromeNotResponding after ``timeout_s``.
    """
    if not IS_WINDOWS or not hwnd:
        return ""
    with _url_lock:
        read = _url_reads.get(hwnd)
        if read is None or time.monotonic() - read.started > URL_RETRY_AFTER_S:
            read = _url_reads[hwnd] = _UrlRead()

            def run(read=read):
                try:
                    read.url = _read_chrome_url_uia(hwnd)
                finally:
                    with _url_lock:
                        if _url_reads.get(hwnd) is read:
                            del _url_reads[hwnd]
                    read.done.set()

            threading.Thread(target=run, name="ChromeUrl", daemon=True).start()
    if not read.done.wait(max(0.0, timeout_s)):
        log.warning("Chrome window %s did not answer within %.1f s", hwnd, timeout_s)
        raise ChromeNotResponding(CHROME_BUSY_TEXT)
    return read.url


def chrome_unresponsive() -> bool:
    """True while an address-bar read has been waiting longer than the normal time limit."""
    now = time.monotonic()
    with _url_lock:
        return any(now - r.started >= URL_TIMEOUT_S for r in _url_reads.values())


def _read_chrome_url_uia(hwnd: int) -> str:
    """The read itself (read-only, via UI Automation).

    Chrome's toolbar is always exposed to UIA (verified), unlike page content.
    Matched by the omnibox class name, which does not change with the UI language.
    """
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            edit = auto.ControlFromHandle(hwnd).EditControl(ClassName="OmniboxViewViews", searchDepth=16)
            if not edit.Exists(0, 0):
                return ""
            return edit.GetValuePattern().Value or ""
    except Exception as exc:
        log.debug("Could not read Chrome address bar: %s", type(exc).__name__)
        return ""


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not IS_WINDOWS:
        return None
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right, r.bottom)


def is_window_alive(hwnd: int) -> bool:
    return bool(IS_WINDOWS and hwnd and user32.IsWindow(hwnd))


def is_minimized(hwnd: int) -> bool:
    return bool(IS_WINDOWS and user32.IsIconic(hwnd))


def get_window_title(hwnd: int) -> str:
    return _window_text(hwnd) if is_window_alive(hwnd) else ""


def describe_window(hwnd: int) -> ChromeWindow | None:
    if not is_window_alive(hwnd):
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = get_window_rect(hwnd) or (0, 0, 0, 0)
    return ChromeWindow(hwnd, _window_text(hwnd), pid.value, _process_exe(pid.value), rect,
                        is_minimized(hwnd))


def list_chrome_windows(include_all_chromium: bool = False) -> list[ChromeWindow]:
    """All visible top-level Chrome browser windows, Meet windows first."""
    if not IS_WINDOWS:
        return []
    found: list[ChromeWindow] = []

    @EnumWindowsProc
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or _class_name(hwnd) != CHROME_CLASS:
                return True
            title = _window_text(hwnd)
            if not title:
                return True
            win = describe_window(hwnd)
            if win and (include_all_chromium or win.exe in CHROME_EXES):
                found.append(win)
        except Exception:  # never let a callback exception escape into Win32
            pass
        return True

    user32.EnumWindows(_cb, 0)
    found.sort(key=lambda w: (not w.is_meeting, w.minimized, w.title.lower()))
    return found


def find_meeting_windows() -> list[ChromeWindow]:
    """Chrome windows whose active tab is a Google Meet or Zoom web meeting."""
    return [w for w in list_chrome_windows() if w.is_meeting]


def pick_window(preferred_hwnd: int = 0) -> ChromeWindow | None:
    """Preferred window if it still exists, else the first Meet/Zoom window."""
    if preferred_hwnd:
        w = describe_window(preferred_hwnd)
        if w and w.exe in CHROME_EXES:
            return w
    meetings = find_meeting_windows()
    return meetings[0] if meetings else None
