"""Send captured questions to the ChatGPT desktop app or a chatgpt.com window.

What it does, step by step (on a background thread):
1. finds the ChatGPT window (desktop app ``ChatGPT.exe`` or a Chrome window
   whose active tab is ChatGPT),
2. waits until you release the hotkey's modifier keys,
3. brings that window to the front and focuses the message box,
4. pastes the question (the controller has put it on the clipboard),
5. optionally presses Enter and returns focus to the meeting window.

Keystrokes are only sent after checking that ChatGPT really is the
foreground window, so text can never land in Meet/Zoom or another app.

Deliberately NOT done: reading ChatGPT's reply back. OpenAI's terms forbid
programmatically extracting output from ChatGPT, so you read the answer in
the ChatGPT window itself (optionally kept on top).
"""
from __future__ import annotations

import ctypes
import logging
import re
import time
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from app.capture import chrome_detector as cd

log = logging.getLogger(__name__)

CHATGPT_EXES = {"chatgpt.exe"}
CHATGPT_TITLE_RE = re.compile(r"\bChatGPT\b", re.I)
# A named chat changes the tab title (e.g. "Interview Answer Format"), so Chrome
# windows are also recognised by the address bar.
CHATGPT_URL_RE = re.compile(r"^(https?://)?(www\.)?(chatgpt\.com|chat\.openai\.com)(/|$)", re.I)
# The chatgpt.com message box. It had this id until December 2026; now it has no id, only the class.
COMPOSER_AUTOMATION_ID = "prompt-textarea"
COMPOSER_CLASS = "ProseMirror"

VK_CONTROL, VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0x10, 0x12, 0x5B, 0x5C
VK_RETURN, VK_V, VK_A, VK_BACK, VK_END = 0x0D, 0x56, 0x41, 0x08, 0x23
SW_RESTORE = 9
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
INPUT_KEYBOARD, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 1, 0x0001, 0x0002


@dataclass(frozen=True)
class ChatGPTWindow:
    hwnd: int
    title: str
    kind: str  # "desktop" or "chrome"

    @property
    def label(self) -> str:
        where = "ChatGPT app" if self.kind == "desktop" else "chatgpt.com in Chrome"
        return f"[{where}] {self.title}  (hwnd {self.hwnd})"


@dataclass
class SendResult:
    ok: bool
    message: str
    focus_ms: float | None = None   # activate ChatGPT + focus the message box
    paste_ms: float | None = None   # paste + verify
    total_ms: float | None = None
    find_ms: float | None = None    # find the window + check the conversation
    keys_ms: float | None = None    # wait until the hotkey is released


def is_chatgpt_url(url: str) -> bool:
    return bool(CHATGPT_URL_RE.match(url.strip()))


def is_chatgpt_window(title: str, exe: str, url_reader: Callable[[], str] | None = None) -> str | None:
    """'desktop', 'chrome' or None. ``url_reader`` is only called for Chrome windows
    whose title does not already say ChatGPT."""
    if exe in CHATGPT_EXES and title.strip():
        return "desktop"
    if exe in cd.CHROME_EXES:
        if CHATGPT_TITLE_RE.search(cd._title_head(title)):
            return "chrome"
        if url_reader is not None and cd.meeting_platform(title) is None and is_chatgpt_url(url_reader()):
            return "chrome"
    return None


FIND_TIMEOUT_S = 2.5  # for all windows together, when Chrome does not answer


def find_chatgpt_windows() -> list[ChatGPTWindow]:
    """Open ChatGPT windows. A Chrome window that does not answer in time is left out."""
    if not cd.IS_WINDOWS:
        return []
    found: list[ChatGPTWindow] = []
    deadline = time.monotonic() + FIND_TIMEOUT_S

    def read_url(hwnd: int) -> str:
        return cd.read_chrome_url(hwnd, min(cd.URL_TIMEOUT_S, deadline - time.monotonic()))

    @cd.EnumWindowsProc
    def _cb(hwnd, _lparam):
        try:
            if not cd.user32.IsWindowVisible(hwnd):
                return True
            w = cd.describe_window(hwnd)
            is_browser_window = w is not None and cd._class_name(hwnd) == cd.CHROME_CLASS
            if w and w.title and (is_browser_window or w.exe in CHATGPT_EXES):
                kind = is_chatgpt_window(w.title, w.exe, lambda: read_url(hwnd))
                if kind:
                    found.append(ChatGPTWindow(hwnd, w.title, kind))
        except Exception:
            pass
        return True

    cd.user32.EnumWindows(_cb, 0)
    found.sort(key=lambda w: w.kind != "desktop")
    return found


# ------------------------------------------------------------------ Win32
if cd.IS_WINDOWS:
    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class Win32Input:
    """Thin wrapper over the Win32 calls (replaced by a fake in tests)."""

    def __init__(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.GetForegroundWindow.restype = wintypes.HWND
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetAncestor.restype = wintypes.HWND
        self.u, self.k = u, k

    def foreground(self) -> int:
        fg = self.u.GetForegroundWindow()
        if not fg:
            return 0
        root = self.u.GetAncestor(fg, 2)  # GA_ROOT
        return int(root or fg)

    def modifiers_down(self) -> bool:
        return any(self.u.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_CONTROL, VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN))

    def activate(self, hwnd: int) -> bool:
        if self.u.IsIconic(hwnd):
            self.u.ShowWindow(hwnd, SW_RESTORE)
        if self.u.SetForegroundWindow(hwnd) and self.foreground() == hwnd:
            return True
        # Foreground lock fallback: attach to the current foreground thread's input queue.
        fg = self.u.GetForegroundWindow()
        fg_tid = self.u.GetWindowThreadProcessId(fg, None) if fg else 0
        my_tid = self.k.GetCurrentThreadId()
        attached = bool(fg_tid and fg_tid != my_tid and self.u.AttachThreadInput(my_tid, fg_tid, True))
        try:
            self.u.BringWindowToTop(hwnd)
            self.u.SetForegroundWindow(hwnd)
        finally:
            if attached:
                self.u.AttachThreadInput(my_tid, fg_tid, False)
        time.sleep(0.05)
        return self.foreground() == hwnd

    def _key(self, vk: int, up: bool) -> "INPUT":
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk == VK_END else 0)
        inp.u.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
        return inp

    def press(self, *vks: int) -> None:
        """Press keys in order, release in reverse (e.g. press(VK_CONTROL, VK_V))."""
        seq = [self._key(vk, False) for vk in vks] + [self._key(vk, True) for vk in reversed(vks)]
        arr = (INPUT * len(seq))(*seq)
        self.u.SendInput(len(seq), ctypes.byref(arr), ctypes.sizeof(INPUT))

    def set_topmost(self, hwnd: int, on: bool) -> None:
        self.u.SetWindowPos(hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def normalize_conversation(url_or_title: str) -> str:
    """Comparable conversation id: "chatgpt.com/c/<id>" for web chats, else the raw value."""
    v = url_or_title.strip()
    m = re.match(r"^(?:https?://)?(?:www\.)?(chatgpt\.com|chat\.openai\.com)(/[^?#]*)?", v, re.I)
    if m:
        return ("chatgpt.com" + (m.group(2) or "/")).rstrip("/").lower()
    return v


def has_chat_id(conversation: str) -> bool:
    """True for "chatgpt.com/c/<uuid>" (also inside a GPT or project).

    Only a plain uuid is final: for about a second after the first message the page shows a
    temporary "/c/local-...<uuid>" (seen December 2026).
    """
    return bool(re.match(r"^chatgpt\.com/(.*/)?c/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$",
                         normalize_conversation(conversation)))


def is_new_chat(conversation: str) -> bool:
    """True for a chatgpt.com page without a final chat id: it gets one after the first message."""
    v = normalize_conversation(conversation)
    return (v == "chatgpt.com" or v.startswith("chatgpt.com/")) and not has_chat_id(v)


def conversation_of(window: ChatGPTWindow) -> str:
    """Which conversation a ChatGPT window shows: its URL for Chrome, its title for the desktop app."""
    if window.kind == "chrome":
        return normalize_conversation(cd.read_chrome_url(window.hwnd)) or "chatgpt.com"
    return "app:" + window.title


class UiaComposer:
    """ChatGPT's message box through UI Automation (see COMPOSER_AUTOMATION_ID / COMPOSER_CLASS).

    Reads only the text of the message box - the user's own input, never ChatGPT's replies.

    Searching the page for the box walks the whole conversation (~0.4 s each time in a long chat),
    so within one send (``session``) the box is looked up once: usually it is simply the focused
    element, because ChatGPT keeps the cursor in it.
    """

    def __init__(self):
        self._ctrl = None
        self._ctrl_hwnd = 0
        self._missing = False  # not found in this send: do not wait for it again

    @contextmanager
    def session(self):
        """One send: COM stays initialised and the found message box is reused."""
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            try:
                yield
            finally:
                self._ctrl, self._ctrl_hwnd, self._missing = None, 0, False

    def _focused(self, hwnd: int):
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient
        try:
            el = _AutomationClient.instance().IUIAutomation.GetFocusedElement()
            if el and (el.CurrentAutomationId == COMPOSER_AUTOMATION_ID
                       or COMPOSER_CLASS in (el.CurrentClassName or "").split()):
                ctrl = auto.Control.CreateControlFromElement(el)
                # Other sites use the same class, so make sure it is in the ChatGPT window.
                top = ctrl.GetTopLevelControl()
                if top is not None and top.NativeWindowHandle == hwnd and self._pick([el]) is not None:
                    return ctrl
        except Exception:
            pass
        return None

    @staticmethod
    def _pick(elements: list):
        """The message box among the possible elements: by id, else the smallest one with the class
        (ChatGPT's large document editor, "canvas", may use the same class)."""
        for el in elements:
            if el.CurrentAutomationId == COMPOSER_AUTOMATION_ID:
                return el
        sized = []
        for el in elements:
            r = el.CurrentBoundingRectangle
            if el.CurrentIsKeyboardFocusable and r.right > r.left and r.bottom > r.top:
                sized.append(((r.right - r.left) * (r.bottom - r.top), el))
        return min(sized, key=lambda s: s[0])[1] if sized else None

    def _find(self, hwnd: int, timeout_s: float):
        import uiautomation as auto
        from uiautomation.uiautomation import _AutomationClient
        if self._ctrl is not None and self._ctrl_hwnd == hwnd:
            return self._ctrl
        uia = _AutomationClient.instance().IUIAutomation
        cond = uia.CreateOrCondition(
            uia.CreatePropertyCondition(30011, COMPOSER_AUTOMATION_ID),  # UIA_AutomationIdPropertyId
            uia.CreateAndCondition(uia.CreatePropertyCondition(30012, COMPOSER_CLASS),  # UIA_ClassNamePropertyId
                                   uia.CreatePropertyCondition(30003, 50004)))  # control type: Edit
        root = uia.ElementFromHandle(hwnd)
        deadline = time.monotonic() + (0 if self._missing else timeout_s)
        while True:
            try:
                found = root.FindAll(4, cond)  # TreeScope_Descendants
                el = self._pick([found.GetElement(i) for i in range(found.Length)])
                if el:
                    self._ctrl, self._ctrl_hwnd = auto.Control.CreateControlFromElement(el), hwnd
                    return self._ctrl
            except Exception:
                pass
            if time.monotonic() >= deadline:
                if not self._missing:
                    log.warning("ChatGPT's message box was not found: its text cannot be checked. "
                                "ChatGPT may have changed its page.")
                self._missing = True
                return None
            time.sleep(0.1)

    def focus(self, hwnd: int, timeout_s: float = 0.8) -> bool:
        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                ctrl = self._focused(hwnd)  # ChatGPT is foreground now; its cursor is usually in the box
                if ctrl is not None:
                    self._ctrl, self._ctrl_hwnd = ctrl, hwnd
                    return True
                ctrl = self._find(hwnd, timeout_s)
                if ctrl is None:
                    return False
                ctrl.SetFocus()
                return True
        except Exception:
            return False

    def text(self, hwnd: int) -> str | None:
        """Current message-box text, or None if it cannot be read."""
        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                ctrl = self._find(hwnd, 0.3)
                if ctrl is None:
                    return None
                # ValuePattern gives the real content ('' when empty). For an empty box Chrome's
                # TextPattern returns the box's label ("Message") instead - verified - so it is only a
                # fallback, and the label itself counts as empty.
                try:
                    return ctrl.GetValuePattern().Value.strip()
                except Exception:
                    pass
                try:
                    text = ctrl.GetTextPattern().DocumentRange.GetText(-1).strip()
                    return "" if text == (ctrl.Name or "").strip() else text
                except Exception:
                    return None
        except Exception:
            return None


def _key(text: str) -> str:
    return re.sub(r"\s+", "", text)


class ChatGPTBridge:
    def __init__(self, win: Win32Input | None = None,
                 finder: Callable[[], list[ChatGPTWindow]] = find_chatgpt_windows,
                 composer=None,
                 conversation_reader: Callable[[ChatGPTWindow], str] = conversation_of,
                 sleep: Callable[[float], None] = time.sleep):
        self._win = win
        self._finder = finder
        self._composer = composer or UiaComposer()
        self._conversation_of = conversation_reader
        self._sleep = sleep
        # A paste that was reported as failed. Its captions are part of the next message again, so if
        # it is still in the message box then, it is replaced instead of being sent twice.
        self._failed_paste = ""

    @property
    def win(self) -> Win32Input:
        if self._win is None:
            self._win = Win32Input()
        return self._win

    def resolve_target(self, preferred_hwnd: int = 0) -> ChatGPTWindow | None:
        wins = self._finder()
        for w in wins:
            if preferred_hwnd and w.hwnd == preferred_hwnd:
                return w
        return wins[0] if wins else None

    def current_conversation(self, window: ChatGPTWindow) -> str:
        return self._conversation_of(window)

    def set_topmost(self, preferred_hwnd: int, on: bool) -> bool:
        target = self.resolve_target(preferred_hwnd)
        if target is None:
            return False
        self.win.set_topmost(target.hwnd, on)
        return True

    def send(self, preferred_hwnd: int, meeting_hwnd: int, auto_send: bool, restore_focus: bool,
             expected_conversation: str = "", message: str = "") -> SendResult:
        """Paste the clipboard into ChatGPT. The caller puts ``message`` on the clipboard first.

        Nothing is typed unless the window still shows ``expected_conversation`` and
        ChatGPT is the foreground window. Text already in the message box is kept and
        sent together with ``message`` (except our own failed paste, see _failed_paste).
        """
        t0 = time.perf_counter()
        target = self.resolve_target(preferred_hwnd)
        if target is None and cd.chrome_unresponsive():
            return SendResult(False, cd.CHROME_BUSY_TEXT + " Nothing was sent.")
        if target is None:
            return SendResult(False, "No ChatGPT window found. Open the ChatGPT app, or chatgpt.com as the "
                                     "active tab of its own Chrome window.")
        if meeting_hwnd and target.hwnd == meeting_hwnd:
            return SendResult(False, "ChatGPT is a tab in the same Chrome window as the meeting. Drag the "
                                     "ChatGPT tab out into its own window.")
        if expected_conversation:
            try:
                now_showing = self._conversation_of(target)
            except cd.ChromeNotResponding:  # cannot verify the conversation: never paste blindly
                return SendResult(False, cd.CHROME_BUSY_TEXT + " Nothing was sent.")
            if normalize_conversation(now_showing) != normalize_conversation(expected_conversation):
                return SendResult(False, f"The ChatGPT window now shows a different conversation ({now_showing}) "
                                         "— nothing was sent. Switch back to your interview chat, or bind the "
                                         "new one in the dashboard.")
        find_ms = (time.perf_counter() - t0) * 1000
        with getattr(self._composer, "session", nullcontext)():
            res = self._send_to(target, t0, auto_send, restore_focus, message)
        res.find_ms = find_ms
        return res

    def _clear_box(self, hwnd: int) -> bool:
        """Empty the message box (only called when it holds nothing but our own paste)."""
        self.win.press(VK_CONTROL, VK_A)
        self.win.press(VK_BACK)
        deadline = time.monotonic() + 0.4
        while True:
            self._sleep(0.02)
            if self._composer.text(hwnd) == "":
                return True
            if time.monotonic() > deadline:
                return False

    ENTER_TIMEOUT_S = 1.0

    def _enter_accepted(self, hwnd: int, want: str) -> bool:
        """After Enter: True once the message has left the box (or if the box cannot be read)."""
        deadline = time.monotonic() + self.ENTER_TIMEOUT_S
        while True:
            self._sleep(0.03)
            left = self._composer.text(hwnd)
            if left is None:
                self._sleep(0.07)
                return True
            if want not in _key(left):
                return True
            if time.monotonic() > deadline:
                return False

    def _send_to(self, target: ChatGPTWindow, t0: float, auto_send: bool, restore_focus: bool,
                 message: str) -> SendResult:
        win = self.win
        # Wait for the user to let go of Ctrl/Shift from the hotkey, otherwise our
        # Ctrl+V/Enter would combine with keys that are still held.
        t_keys = time.perf_counter()
        deadline = time.monotonic() + 2.0
        while win.modifiers_down():
            if time.monotonic() > deadline:
                return SendResult(False, "Release the hotkey keys — nothing was sent.")
            self._sleep(0.03)
        previous = win.foreground()
        t_focus = time.perf_counter()
        keys_ms = (t_focus - t_keys) * 1000
        if not win.activate(target.hwnd):
            return SendResult(False, "Windows did not allow switching to ChatGPT. Click the ChatGPT window "
                                     "once, then try again.")
        in_box = self._composer.focus(target.hwnd)
        self._sleep(0.05)
        focus_ms = (time.perf_counter() - t_focus) * 1000
        if win.foreground() != target.hwnd:  # guard: never type into another app
            return SendResult(False, "Focus left ChatGPT before pasting — nothing was sent.", focus_ms=focus_ms)
        existing = self._composer.text(target.hwnd)
        t_paste = time.perf_counter()
        if existing and in_box and _key(existing) in (_key(self._failed_paste), _key(message)):
            if self._clear_box(target.hwnd):
                existing = ""
        if existing:  # the user's text, or a paste that still waits for Enter: add ours after it
            win.press(VK_CONTROL, VK_END)
            win.press(VK_SHIFT, VK_RETURN)  # a new line; does not send
            win.press(VK_SHIFT, VK_RETURN)
        if win.foreground() != target.hwnd:
            return SendResult(False, "Focus left ChatGPT before pasting — nothing was sent.", focus_ms=focus_ms)
        with_text = " (with the text that was in its message box)" if existing else ""
        win.press(VK_CONTROL, VK_V)
        if message:
            # Check the paste arrived as soon as it does, instead of a fixed wait.
            want = _key(message)[:20]
            before = _key(existing or "").count(want)  # an earlier paste can start with the same words
            deadline = time.monotonic() + 0.6
            while True:
                self._sleep(0.03)
                pasted = self._composer.text(target.hwnd)
                if pasted is None or _key(pasted).count(want) > before:
                    break  # arrived (or the box cannot be read: nothing more to check)
                if time.monotonic() > deadline:
                    self._failed_paste = message  # it may still arrive late
                    if len(message) > 4500:
                        return SendResult(False, "ChatGPT may have turned the long text into an attachment. Check "
                                                 "its message box: send it there, or clear it and try again.",
                                          focus_ms=focus_ms)
                    return SendResult(False, "The paste did not reach the ChatGPT message box (focus problem). "
                                             "Nothing was sent.", focus_ms=focus_ms)
        else:
            self._sleep(0.15)
        paste_ms = (time.perf_counter() - t_paste) * 1000
        self._failed_paste = ""
        if not auto_send:
            return SendResult(True, f"Pasted into ChatGPT{with_text} — press Enter there to send.", focus_ms, paste_ms,
                              (time.perf_counter() - t0) * 1000, keys_ms=keys_ms)
        if win.foreground() != target.hwnd:
            self._failed_paste = message
            return SendResult(False, "Pasted, but focus left ChatGPT — press Enter in ChatGPT to send.",
                              focus_ms, paste_ms)
        win.press(VK_RETURN)
        if message and not self._enter_accepted(target.hwnd, _key(message)[:20]):
            # E.g. ChatGPT is still writing the previous answer. The text is there, so it counts as pasted.
            return SendResult(True, "Pasted, but ChatGPT has not sent it yet — press Enter in ChatGPT.",
                              focus_ms, paste_ms, (time.perf_counter() - t0) * 1000, keys_ms=keys_ms)
        if restore_focus and previous and previous != target.hwnd:
            if not message:
                self._sleep(0.1)
            win.activate(previous)
        return SendResult(True, f"Sent to ChatGPT{with_text} — read the answer in the ChatGPT window.", focus_ms, paste_ms,
                          (time.perf_counter() - t0) * 1000, keys_ms=keys_ms)
