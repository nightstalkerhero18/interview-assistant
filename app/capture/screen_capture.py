"""Capture only the caption region of the Chrome window.

Two methods:

* ``window`` – ``PrintWindow(PW_RENDERFULLCONTENT)`` renders the Chrome window
  into an off-screen bitmap. Works when other windows (including this app's
  floating window) cover Meet. Does not work while Chrome is minimized.
* ``screen`` – copies the region from the screen with ``mss`` (BitBlt). Needs the
  region to be visible on screen.

The region is stored as fractions of the window rectangle, so moving,
resizing, changing monitor or display scaling keeps it aligned.
"""
from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass

from PIL import Image

from app.capture.chrome_detector import IS_WINDOWS, get_window_rect, is_minimized
from app.config.settings import OcrRegion

log = logging.getLogger(__name__)

PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0
SRCCOPY = 0x00CC0020
GA_ROOT = 2


@dataclass
class RegionRect:
    left: int
    top: int
    width: int
    height: int


def region_to_rect(window_rect: tuple[int, int, int, int], region: OcrRegion) -> RegionRect:
    """Window-relative pixel rectangle for a fractional region."""
    l, t, r, b = window_rect
    w, h = max(r - l, 1), max(b - t, 1)
    x = int(round(region.left * w))
    y = int(round(region.top * h))
    rw = max(1, min(int(round(region.width * w)), w - x))
    rh = max(1, min(int(round(region.height * h)), h - y))
    return RegionRect(x, y, rw, rh)


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                    ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]


def capture_window_region(hwnd: int, rect: RegionRect) -> Image.Image | None:
    """Render the window via PrintWindow (works when occluded) and keep only ``rect``.

    PrintWindow ignores viewport offsets, so the window is rendered into a
    full-size memory bitmap and only the region is BitBlt-copied out and
    converted; the full frame never leaves GDI memory.
    """
    if not IS_WINDOWS:
        return None
    wr = get_window_rect(hwnd)
    if not wr:
        return None
    ww, wh = wr[2] - wr[0], wr[3] - wr[1]
    if ww <= 0 or wh <= 0:
        return None
    wdc = user32.GetWindowDC(hwnd)
    if not wdc:
        return None
    full_dc = gdi32.CreateCompatibleDC(wdc)
    full_bmp = gdi32.CreateCompatibleBitmap(wdc, ww, wh)
    old_full = gdi32.SelectObject(full_dc, full_bmp)
    reg_dc = gdi32.CreateCompatibleDC(wdc)
    reg_bmp = gdi32.CreateCompatibleBitmap(wdc, rect.width, rect.height)
    old_reg = gdi32.SelectObject(reg_dc, reg_bmp)
    try:
        if not user32.PrintWindow(hwnd, full_dc, PW_RENDERFULLCONTENT):
            return None
        gdi32.BitBlt(reg_dc, 0, 0, rect.width, rect.height, full_dc, rect.left, rect.top, SRCCOPY)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = rect.width
        bmi.bmiHeader.biHeight = -rect.height  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(rect.width * rect.height * 4)
        gdi32.SelectObject(reg_dc, old_reg)
        lines = gdi32.GetDIBits(reg_dc, reg_bmp, 0, rect.height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines != rect.height:
            return None
        return Image.frombuffer("RGB", (rect.width, rect.height), buf.raw, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(reg_dc, old_reg)
        gdi32.SelectObject(full_dc, old_full)
        gdi32.DeleteObject(reg_bmp)
        gdi32.DeleteObject(full_bmp)
        gdi32.DeleteDC(reg_dc)
        gdi32.DeleteDC(full_dc)
        user32.ReleaseDC(hwnd, wdc)


_mss = None


def capture_screen_region(window_rect: tuple[int, int, int, int], rect: RegionRect) -> Image.Image | None:
    global _mss
    try:
        import mss
    except ImportError:
        return None
    if _mss is None:
        _mss = mss.mss()
    mon = {"left": window_rect[0] + rect.left, "top": window_rect[1] + rect.top,
           "width": rect.width, "height": rect.height}
    shot = _mss.grab(mon)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def capture_full_window(hwnd: int) -> Image.Image | None:
    """Whole window image (used by the OCR calibration dialog)."""
    wr = get_window_rect(hwnd)
    if not wr:
        return None
    rect = RegionRect(0, 0, wr[2] - wr[0], wr[3] - wr[1])
    img = capture_window_region(hwnd, rect)
    if (img is None or is_pure_black(img)) and region_visible_owner_ok(hwnd, wr, rect):
        img = capture_screen_region(wr, rect)
    return img


def is_blank(img: Image.Image) -> bool:
    lo, hi = img.convert("L").getextrema()
    return hi - lo < 4


def is_pure_black(img: Image.Image) -> bool:
    """PrintWindow failure signature (all zero). A dark-but-empty caption area is not this."""
    return img.convert("L").getextrema() == (0, 0)


def region_visible_owner_ok(hwnd: int, window_rect: tuple[int, int, int, int], rect: RegionRect) -> bool:
    """True if the Chrome window itself is what is visible over the region.

    Screen copies read whatever is on screen; this guard prevents OCR of
    other applications when Chrome is covered or another window is on top.
    """
    if not IS_WINDOWS:
        return False
    xs = (rect.left + 2, rect.left + rect.width // 2, rect.left + rect.width - 3)
    ys = (rect.top + 2, rect.top + rect.height // 2, rect.top + rect.height - 3)
    for x in xs:
        for y in ys:
            pt = wintypes.POINT(window_rect[0] + x, window_rect[1] + y)
            child = user32.WindowFromPoint(pt)
            root = user32.GetAncestor(child, GA_ROOT) if child else 0
            if root != hwnd:
                return False
    return True


class RegionGrabber:
    """Grabs the configured caption region, with automatic method fallback."""

    def __init__(self, method: str = "window"):
        self.method = method
        self._fallback_to_screen = False
        self.last_error = ""

    def grab(self, hwnd: int, region: OcrRegion) -> Image.Image | None:
        wr = get_window_rect(hwnd)
        if not wr:
            self.last_error = "Chrome window not found"
            return None
        if is_minimized(hwnd):
            self.last_error = "Chrome is minimized — OCR needs the Meet window restored"
            return None
        rect = region_to_rect(wr, region)
        img = None
        self.last_error = ""
        if self.method == "window" and not self._fallback_to_screen:
            img = capture_window_region(hwnd, rect)
            if img is not None and is_pure_black(img) and self._printwindow_broken(hwnd, wr):
                log.info("PrintWindow renders black on this system; using guarded screen copy")
                self._fallback_to_screen = True
                img = None
        if img is None and (self.method == "screen" or self._fallback_to_screen):
            if not region_visible_owner_ok(hwnd, wr, rect):
                self.last_error = ("Caption region is covered by another window — move it, "
                                   "or use the 'window' OCR capture method")
                return None
            img = capture_screen_region(wr, rect)
        if img is None and not self.last_error:
            self.last_error = "Window capture failed"
        return img

    @staticmethod
    def _printwindow_broken(hwnd: int, wr: tuple[int, int, int, int]) -> bool:
        full = capture_window_region(hwnd, RegionRect(0, 0, wr[2] - wr[0], wr[3] - wr[1]))
        return full is None or is_pure_black(full)
