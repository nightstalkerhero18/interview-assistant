from types import SimpleNamespace

from app.ai.prompt_builder import build_chatgpt_primer, build_chatgpt_question
from app.ai.context_manager import InterviewContext
from app.capture.caption_buffer import CapturedQuestion
from app.chatgpt.bridge import VK_A, VK_BACK, VK_CONTROL, VK_END, VK_RETURN, VK_SHIFT, VK_V, ChatGPTBridge, ChatGPTWindow, UiaComposer, has_chat_id, is_chatgpt_window, is_new_chat

MEETING, CHATGPT, OTHER = 100, 200, 300


class FakeWin:
    def __init__(self, fg=MEETING, modifiers_for=0, activation_ok=True, steal_after=None):
        self.fg = fg
        self.mods_left = modifiers_for
        self.activation_ok = activation_ok
        self.steal_after = steal_after  # focus moves to OTHER after N foreground() checks
        self.calls = []
        self.checks = 0

    def foreground(self):
        self.checks += 1
        if self.steal_after is not None and self.checks > self.steal_after:
            self.fg = OTHER
        return self.fg

    def modifiers_down(self):
        if self.mods_left > 0:
            self.mods_left -= 1
            return True
        return False

    def activate(self, hwnd):
        self.calls.append(("activate", hwnd))
        if self.activation_ok:
            self.fg = hwnd
        return self.activation_ok

    def press(self, *vks):
        self.calls.append(("press",) + vks)

    def set_topmost(self, hwnd, on):
        self.calls.append(("topmost", hwnd, on))


class FakeComposer:
    """Message box: starts with ``existing`` text; a paste puts ``after_paste`` there."""

    def __init__(self, win=None, existing="", after_paste=None, takes_enter=True):
        self.win, self.existing, self.after_paste = win, existing, after_paste
        self.takes_enter = takes_enter

    def focus(self, hwnd):
        return True

    def text(self, hwnd):
        pasted = self.win is not None and any(c[0] == "press" and c[1:] == (VK_CONTROL, VK_V) for c in self.win.calls)
        if pasted:
            entered = ("press", VK_RETURN) in self.win.calls
            return "" if entered and self.after_paste and self.takes_enter else self.after_paste
        return self.existing


def bridge(win, windows=None, composer=None, conversation="chatgpt.com/c/abc"):
    wins = [ChatGPTWindow(CHATGPT, "ChatGPT", "desktop")] if windows is None else windows
    return ChatGPTBridge(win=win, finder=lambda: wins, composer=composer or FakeComposer(win),
                         conversation_reader=lambda w: conversation, sleep=lambda s: None)


def presses(win):
    return [c[1:] for c in win.calls if c[0] == "press"]


def test_paste_only_leaves_focus_in_chatgpt():
    win = FakeWin()
    res = bridge(win).send(0, MEETING, auto_send=False, restore_focus=True)
    assert res.ok and "press Enter" in res.message
    assert presses(win) == [(VK_CONTROL, VK_V)]
    assert win.fg == CHATGPT


def test_auto_send_and_return_to_meeting():
    win = FakeWin()
    res = bridge(win).send(0, MEETING, auto_send=True, restore_focus=True)
    assert res.ok
    assert presses(win) == [(VK_CONTROL, VK_V), (VK_RETURN,)]
    assert win.calls[-1] == ("activate", MEETING) and win.fg == MEETING


def test_waits_for_modifier_release():
    win = FakeWin(modifiers_for=5)
    assert bridge(win).send(0, MEETING, False, False).ok
    assert win.mods_left == 0


def test_no_chatgpt_window():
    win = FakeWin()
    res = bridge(win, windows=[]).send(0, MEETING, True, True)
    assert not res.ok and "No ChatGPT window" in res.message
    assert win.calls == []


def test_chatgpt_tab_in_meeting_window_is_refused():
    win = FakeWin()
    res = bridge(win, windows=[ChatGPTWindow(MEETING, "ChatGPT - Google Chrome", "chrome")]).send(0, MEETING, True, True)
    assert not res.ok and "same Chrome window" in res.message
    assert win.calls == []


def test_activation_blocked_sends_nothing():
    win = FakeWin(activation_ok=False)
    res = bridge(win).send(0, MEETING, True, True)
    assert not res.ok
    assert presses(win) == []


def test_focus_stolen_before_paste_sends_nothing():
    win = FakeWin(steal_after=1)  # 1st check = "previous" window, then focus jumps elsewhere
    res = bridge(win).send(0, MEETING, True, True)
    assert not res.ok and "nothing was sent" in res.message
    assert presses(win) == []


def test_preferred_window_selected():
    wins = [ChatGPTWindow(CHATGPT, "ChatGPT", "desktop"), ChatGPTWindow(555, "ChatGPT - Google Chrome", "chrome")]
    win = FakeWin()
    assert bridge(win, wins).send(555, MEETING, False, False).ok
    assert ("activate", 555) in win.calls


def test_topmost():
    win = FakeWin()
    assert bridge(win).set_topmost(0, True)
    assert win.calls == [("topmost", CHATGPT, True)]


def test_window_classification():
    assert is_chatgpt_window("ChatGPT", "chatgpt.exe") == "desktop"
    assert is_chatgpt_window("ChatGPT - Google Chrome", "chrome.exe") == "chrome"
    assert is_chatgpt_window("React memo question - ChatGPT - Google Chrome", "chrome.exe") == "chrome"
    assert is_chatgpt_window("Meet - abc-defg-hij - Google Chrome", "chrome.exe") is None
    assert is_chatgpt_window("ChatGPT notes.txt - Notepad", "notepad.exe") is None


def test_chatgpt_messages():
    from app.config.settings import DEFAULT_ANSWER_STYLE
    primer = build_chatgpt_primer(InterviewContext(company="Acme", resume="Built payments at Foo"),
                                  DEFAULT_ANSWER_STYLE)
    assert "Acme" in primer and "Built payments at Foo" in primer and "Ready" in primer
    assert "sound like natural human speech" in primer
    q = CapturedQuestion(text="What is idempotency?", paragraphs=[], context="You: hi")
    msg = build_chatgpt_question(q)
    assert "What is idempotency?" in msg
    assert "You: hi" not in msg  # spec: no historical transcript, only the latest question
    assert "Built payments" not in msg  # resume is only sent once, in the primer
    # The rules are in the setup, so the text around the captions stays short.
    assert "wrong words and missing punctuation" in primer and 'reply only "Noted"' in primer
    assert len(msg) - len(q.text) < 370
    assert "Answer in the language the interviewer is using now" in primer and '(""")' in primer


def test_named_chat_detected_by_url():
    from app.chatgpt.bridge import is_chatgpt_url
    title = "Interview Answer Format - Google Chrome"
    assert is_chatgpt_window(title, "chrome.exe") is None
    assert is_chatgpt_window(title, "chrome.exe", lambda: "chatgpt.com/c/6adb5304") == "chrome"
    assert is_chatgpt_window(title, "chrome.exe", lambda: "https://chat.openai.com/") == "chrome"
    assert is_chatgpt_window(title, "chrome.exe", lambda: "notchatgpt.com/x") is None
    # a meeting window is never treated as ChatGPT, and its URL is not even read
    assert is_chatgpt_window("Meet - hsi-yjnn-yft - Google Chrome", "chrome.exe",
                             lambda: (_ for _ in ()).throw(AssertionError("read"))) is None
    assert is_chatgpt_url("chatgpt.com") and not is_chatgpt_url("google.com/search?q=chatgpt.com")


def test_wrong_conversation_sends_nothing():
    win = FakeWin()
    res = bridge(win, conversation="chatgpt.com/c/other").send(0, MEETING, True, True,
                                                               expected_conversation="https://chatgpt.com/c/abc?x=1")
    assert not res.ok and "different conversation" in res.message
    assert win.calls == []


def test_new_chat_and_chat_with_id_are_told_apart():
    for new in ("chatgpt.com", "https://chatgpt.com/", "chatgpt.com/?temporary-chat=true", "chatgpt.com/g/g-abc",
                "chatgpt.com/c/WEB:6b0f1c2a-1111-83ea-a8fd-0123456789ab", "chatgpt.com/c/local-chat-6b0f1c2a-1111-83ea-a8fd-0123456789ab"):
        assert is_new_chat(new) and not has_chat_id(new), new
    for chat in ("chatgpt.com/c/6b0f1c2a-1111-83ea-a8fd-0123456789ab", "https://www.chatgpt.com/g/g-p-1/c/6B0F1C2A-1111-83EA-A8FD-0123456789AB?x=1"):
        assert has_chat_id(chat) and not is_new_chat(chat), chat
    for other in ("app:ChatGPT", "google.com", ""):
        assert not is_new_chat(other) and not has_chat_id(other), other


def test_same_conversation_url_forms_match():
    win = FakeWin()
    res = bridge(win, conversation="chatgpt.com/c/ABC").send(0, MEETING, False, False,
                                                             expected_conversation="https://www.chatgpt.com/c/abc/")
    assert res.ok


class Box(FakeWin):
    """Window and message box in one: the keys really change the text. Enter sends if ``takes_enter``."""

    def __init__(self, text="", takes_enter=True, takes_paste=True):
        super().__init__()
        self.box, self.clipboard, self.sent = text, "", []
        self.takes_enter, self.takes_paste, self.selected = takes_enter, takes_paste, False

    def press(self, *vks):
        super().press(*vks)
        if vks == (VK_CONTROL, VK_A):
            self.selected = True
            return
        if vks == (VK_BACK,):
            self.box = "" if self.selected else self.box[:-1]
        elif vks == (VK_SHIFT, VK_RETURN):
            self.box += "\n"
        elif vks == (VK_CONTROL, VK_V) and self.takes_paste:
            self.box = self.clipboard if self.selected else self.box + self.clipboard
        elif vks == (VK_RETURN,) and self.takes_enter:
            self.sent.append(self.box)
            self.box = ""
        self.selected = False

    def focus(self, hwnd):
        return True

    def text(self, hwnd):
        return self.box.strip()


def send(b, win, message, auto_send=True):
    win.clipboard = message
    win.fg = MEETING
    return b.send(0, MEETING, auto_send, True, message=message)


CAPTIONS = "New captions since my last message: "


def test_text_typed_in_the_message_box_is_sent_with_the_captions():
    win = Box("answer in Spanish")
    res = send(bridge(win, composer=win), win, CAPTIONS + "one")
    assert res.ok and "with the text that was in its message box" in res.message
    assert win.sent == ["answer in Spanish\n\n" + CAPTIONS + "one"]
    assert (VK_CONTROL, VK_END) in presses(win) and (VK_CONTROL, VK_A) not in presses(win)
    assert win.fg == MEETING


def test_paste_waiting_for_enter_is_kept():
    """It counts as pasted, so its captions are not in the next message: replacing it would lose them."""
    win = Box(takes_enter=False)
    b = bridge(win, composer=win)
    b.ENTER_TIMEOUT_S = 0.05
    assert send(b, win, CAPTIONS + "one").ok and win.sent == []
    win.takes_enter = True
    assert send(b, win, CAPTIONS + "two").ok
    assert win.sent == [CAPTIONS + "one\n\n" + CAPTIONS + "two"]


def test_failed_paste_still_in_the_box_is_replaced():
    win = Box(takes_paste=False)
    b = bridge(win, composer=win)
    assert not send(b, win, CAPTIONS + "one").ok
    win.box, win.takes_paste = CAPTIONS + "one", True  # it arrived late
    assert send(b, win, CAPTIONS + "one two").ok
    assert win.sent == [CAPTIONS + "one two"]


def test_failed_paste_with_typed_text_is_never_deleted():
    win = Box(takes_paste=False)
    b = bridge(win, composer=win)
    assert not send(b, win, CAPTIONS + "one").ok
    win.box, win.takes_paste = "mine " + CAPTIONS + "one", True
    assert send(b, win, CAPTIONS + "one two").ok
    assert win.sent[0].startswith("mine ") and win.sent[0].endswith("one two")


def test_second_paste_that_does_not_arrive_is_noticed():
    """The earlier paste starts with the same words, so finding them is not enough."""
    win = Box(CAPTIONS + "one", takes_paste=False)
    res = send(bridge(win, composer=win), win, CAPTIONS + "two")
    assert not res.ok and win.sent == []


def test_same_message_again_is_not_doubled():
    win = Box()
    b = bridge(win, composer=win)
    send(b, win, CAPTIONS + "one", auto_send=False)
    assert send(b, win, CAPTIONS + "one").ok
    assert win.sent == [CAPTIONS + "one"]


def test_paste_that_did_not_land_is_reported_and_not_submitted():
    win = FakeWin()
    res = bridge(win, composer=FakeComposer(win, after_paste="")).send(
        0, MEETING, True, True, message="Interviewer's latest question: How many years?")
    assert not res.ok and "did not reach" in res.message
    assert presses(win) == [(VK_CONTROL, VK_V)]  # no Enter


def test_timings_reported():
    win = FakeWin()
    res = bridge(win, composer=FakeComposer(win, after_paste="Q: How many years?")).send(
        0, MEETING, True, True, message="Q: How many years?")
    assert res.ok and res.focus_ms is not None and res.paste_ms is not None and res.total_ms is not None


def test_enter_not_taken_by_chatgpt_is_reported():
    """ChatGPT may ignore Enter while it is still writing: say so and stay in ChatGPT."""
    win = FakeWin()
    b = bridge(win, composer=FakeComposer(win, after_paste="Q: How many years?", takes_enter=False))
    b.ENTER_TIMEOUT_S = 0.05
    res = b.send(0, MEETING, True, True, message="Q: How many years?")
    assert res.ok and "press Enter in ChatGPT" in res.message
    assert presses(win) == [(VK_CONTROL, VK_V), (VK_RETURN,)]  # Enter is not pressed twice
    assert win.fg == CHATGPT


class FakeElement:
    def __init__(self, name, size, automation_id="", focusable=True):
        self.name, self.CurrentAutomationId, self.CurrentIsKeyboardFocusable = name, automation_id, focusable
        self.CurrentBoundingRectangle = SimpleNamespace(left=0, top=0, right=size[0], bottom=size[1])


def test_message_box_found_on_old_and_new_chatgpt_pages():
    box = FakeElement("box", (500, 36))
    canvas = FakeElement("canvas", (700, 900))
    hidden = FakeElement("hidden", (0, 0))
    old = FakeElement("old", (900, 900), automation_id="prompt-textarea")
    pick = UiaComposer._pick
    assert pick([canvas, hidden, box]) is box
    assert pick([box, old]) is old  # the id is certain
    assert pick([]) is None and pick([hidden]) is None
