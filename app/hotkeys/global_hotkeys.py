"""System-wide hotkeys via the Win32 ``RegisterHotKey`` API.

* No keyboard hook and no admin rights; Windows delivers WM_HOTKEY only for
  the registered combinations, so overhead is essentially zero.
* A registered combination is consumed by Windows: Ctrl+Enter will NOT reach
  Google Meet (nothing is typed or sent into the meeting). The flip side is
  that Ctrl+Enter is unavailable to other apps while this app runs — change
  the binding in Settings if that matters.
* If another program already owns a combination, registration fails; this is
  reported per hotkey instead of crashing.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_APP_REREGISTER = 0x8000 + 17

_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "shift": MOD_SHIFT, "alt": MOD_ALT,
         "win": MOD_WIN, "windows": MOD_WIN, "meta": MOD_WIN}
_NAMED_KEYS = {
    "enter": 0x0D, "return": 0x0D, "space": 0x20, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA,
    "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
}
for _i in range(1, 25):
    _NAMED_KEYS[f"f{_i}"] = 0x70 + _i - 1


class HotkeyParseError(ValueError):
    pass


@dataclass(frozen=True)
class Hotkey:
    modifiers: int
    vk: int
    text: str

    def __str__(self) -> str:
        return self.text


def parse_hotkey(text: str) -> Hotkey:
    """Parse strings like 'ctrl+enter', 'Ctrl+Shift+R', 'alt+f9'."""
    if not text or not text.strip():
        raise HotkeyParseError("empty hotkey")
    parts = [p.strip().lower() for p in text.replace(" ", "").split("+")]
    if any(not p for p in parts):
        # allow "ctrl++" style is not supported; give a clear error
        raise HotkeyParseError(f"invalid hotkey '{text}'")
    mods = 0
    key_parts = []
    for p in parts:
        if p in _MODS:
            mods |= _MODS[p]
        else:
            key_parts.append(p)
    if len(key_parts) != 1:
        raise HotkeyParseError(f"hotkey '{text}' must contain exactly one non-modifier key")
    key = key_parts[0]
    if key in _NAMED_KEYS:
        vk = _NAMED_KEYS[key]
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    else:
        raise HotkeyParseError(f"unknown key '{key}' in '{text}'")
    if mods == 0:
        raise HotkeyParseError(f"hotkey '{text}' needs at least one modifier (ctrl/alt/shift/win)")
    return Hotkey(mods, vk, normalize_hotkey_text(mods, key))


def normalize_hotkey_text(mods: int, key: str) -> str:
    names = []
    if mods & MOD_CONTROL:
        names.append("Ctrl")
    if mods & MOD_SHIFT:
        names.append("Shift")
    if mods & MOD_ALT:
        names.append("Alt")
    if mods & MOD_WIN:
        names.append("Win")
    names.append(key.upper() if len(key) == 1 else key.capitalize())
    return "+".join(names)


@dataclass
class RegistrationResult:
    action: str
    hotkey: str
    ok: bool
    error: str = ""


class _Win32Api:
    """Indirection so tests can replace the Win32 calls."""

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self.user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        self.user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                             wintypes.UINT, wintypes.UINT]

    def register(self, hid: int, mods: int, vk: int) -> tuple[bool, int]:
        ok = bool(self.user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk))
        return ok, (0 if ok else ctypes.get_last_error())

    def unregister(self, hid: int) -> None:
        self.user32.UnregisterHotKey(None, hid)

    def thread_id(self) -> int:
        return self.kernel32.GetCurrentThreadId()

    def get_message(self, msg) -> int:
        return self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)

    def ensure_queue(self) -> None:
        msg = wintypes.MSG()
        self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

    def post(self, tid: int, message: int) -> None:
        self.user32.PostThreadMessageW(tid, message, 0, 0)


class GlobalHotkeyManager:
    """Registers hotkeys on a dedicated thread with its own message loop.

    Callbacks are invoked on the hotkey thread; the GUI layer must marshal
    them to the Qt thread (it does, through signals).
    """

    def __init__(self, on_result: Callable[[list[RegistrationResult]], None] | None = None,
                 api: _Win32Api | None = None):
        self._bindings: dict[str, tuple[str, Callable[[], None]]] = {}
        self._on_result = on_result or (lambda results: None)
        self._api = api
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._ready = threading.Event()
        self._id_to_action: dict[int, str] = {}
        self._lock = threading.Lock()
        self.last_results: list[RegistrationResult] = []

    def set_bindings(self, bindings: dict[str, tuple[str, Callable[[], None]]]) -> None:
        """bindings: action -> (hotkey text, callback). Re-registers if running."""
        with self._lock:
            self._bindings = dict(bindings)
        if self._thread and self._thread.is_alive() and self._tid:
            self._api.post(self._tid, WM_APP_REREGISTER)

    def start(self) -> None:
        if sys.platform != "win32":
            self.last_results = [RegistrationResult(a, h, False, "global hotkeys require Windows")
                                 for a, (h, _) in self._bindings.items()]
            self._on_result(self.last_results)
            return
        if self._api is None:
            self._api = _Win32Api()
        self._thread = threading.Thread(target=self._run, name="GlobalHotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def stop(self) -> None:
        if self._thread and self._thread.is_alive() and self._tid:
            self._api.post(self._tid, WM_QUIT)
            self._thread.join(2.0)

    # ------------------------------------------------------------ internals
    def register_all(self) -> list[RegistrationResult]:
        """Must run on the hotkey thread (RegisterHotKey binds to the calling thread)."""
        for hid in list(self._id_to_action):
            self._api.unregister(hid)
        self._id_to_action.clear()
        results: list[RegistrationResult] = []
        seen: dict[tuple[int, int], str] = {}
        with self._lock:
            items = list(self._bindings.items())
        for idx, (action, (text, _cb)) in enumerate(items, start=1):
            try:
                hk = parse_hotkey(text)
            except HotkeyParseError as exc:
                results.append(RegistrationResult(action, text, False, str(exc)))
                continue
            combo = (hk.modifiers, hk.vk)
            if combo in seen:
                results.append(RegistrationResult(action, hk.text, False, f"same key as '{seen[combo]}'"))
                continue
            ok, err = self._api.register(idx, hk.modifiers, hk.vk)
            if ok:
                self._id_to_action[idx] = action
                seen[combo] = action
                results.append(RegistrationResult(action, hk.text, True))
            else:
                reason = "already used by another application" if err == 1409 else f"Win32 error {err}"
                results.append(RegistrationResult(action, hk.text, False, reason))
        for r in results:
            if r.ok:
                log.info("Hotkey %s -> %s", r.hotkey, r.action)
            else:
                log.warning("Hotkey %s for %s not registered: %s", r.hotkey, r.action, r.error)
        self.last_results = results
        return results

    def dispatch(self, hotkey_id: int) -> None:
        action = self._id_to_action.get(hotkey_id)
        if not action:
            return
        with self._lock:
            entry = self._bindings.get(action)
        if entry:
            try:
                entry[1]()
            except Exception:
                log.exception("Hotkey callback for %s failed", action)

    def _run(self) -> None:
        self._api.ensure_queue()
        self._tid = self._api.thread_id()
        self._on_result(self.register_all())
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while True:
                r = self._api.get_message(msg)
                if r == 0 or r == -1:
                    break
                if msg.message == WM_HOTKEY:
                    self.dispatch(int(msg.wParam))
                elif msg.message == WM_APP_REREGISTER:
                    self._on_result(self.register_all())
        finally:
            for hid in list(self._id_to_action):
                self._api.unregister(hid)
            self._id_to_action.clear()
