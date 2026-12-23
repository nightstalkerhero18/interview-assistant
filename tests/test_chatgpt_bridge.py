from app.ai.prompt_builder import build_chatgpt_primer, build_chatgpt_question
from app.ai.context_manager import InterviewContext
from app.capture.caption_buffer import CapturedQuestion
from app.chatgpt.bridge import VK_CONTROL, VK_RETURN, VK_V, ChatGPTBridge, ChatGPTWindow, is_chatgpt_window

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

    def __init__(self, win=None, existing="", after_paste=None):
        self.win, self.existing, self.after_paste = win, existing, after_paste

    def focus(self, hwnd):
        return True

    def text(self, hwnd):
        pasted = self.win is not None and any(c[0] == "press" and c[1:] == (VK_CONTROL, VK_V) for c in self.win.calls)
        if pasted:
            return self.after_paste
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


def test_same_conversation_url_forms_match():
    win = FakeWin()
    res = bridge(win, conversation="chatgpt.com/c/ABC").send(0, MEETING, False, False,
                                                             expected_conversation="https://www.chatgpt.com/c/abc/")
    assert res.ok


def test_existing_text_in_message_box_is_not_overwritten():
    win = FakeWin()
    res = bridge(win, composer=FakeComposer(win, existing="my draft")).send(0, MEETING, True, True)
    assert not res.ok and "already contains text" in res.message
    assert presses(win) == []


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
