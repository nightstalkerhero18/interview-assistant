"""Ctrl+Enter flow in the real controller (offscreen Qt, fake ChatGPT bridge)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.capture.caption_buffer import CaptionBlock  # noqa: E402
from app.chatgpt.bridge import ChatGPTWindow, SendResult  # noqa: E402
from app.config.settings import SettingsStore  # noqa: E402


def _spin(ms=300):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class FakeBridge:
    def __init__(self):
        self.sent = []

    def resolve_target(self, hwnd=0):
        return ChatGPTWindow(42, "Interview Answer Format - Google Chrome", "chrome")

    def current_conversation(self, window):
        return "chatgpt.com/c/abc"

    def send(self, hwnd, meeting_hwnd, auto_send, restore_focus, expected_conversation="", message=""):
        self.sent.append((message, expected_conversation))
        return SendResult(True, "Pasted", 10.0, 20.0, 30.0)

    def set_topmost(self, *a):
        return True


@pytest.fixture
def controller(tmp_path):
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    s = store.load()
    s.caption_min_wait_ms = 0
    s.caption_settle_ms = 0
    s.confirm_conversation = False
    s.captions_folder = str(tmp_path / "caps")
    store.save(s)
    c = AppController(app, store, simulate=True, fake_ai=False)
    c.chatgpt = FakeBridge()
    yield c
    c.engine.shutdown()


def _lines(message):
    """Header, caption lines, instruction (without the quotes and the empty line at the end)."""
    assert message.count('"""') == 2 and message.endswith("\n\n")
    return [line for line in message.splitlines() if line not in ('"""', "")]


def _press(c):
    c._last_ask = 0
    c.ask()
    _spin()


def test_ctrl_enter_sends_latest_question_in_spec_format(controller):
    c = controller
    c.settings.send_mode = "latest_question"
    assert c.settings.answer_target == "chatgpt"
    c.buffer.update([CaptionBlock("Please introduce yourself. Okay, thank you. How many years have you "
                                  "worked as a full-stack engineer?", "Sarah")])
    _press(c)
    assert len(c.chatgpt.sent) == 1
    message, conversation = c.chatgpt.sent[0]
    assert message.splitlines()[2] == "How many years have you worked as a full-stack engineer?"
    assert message.startswith("Recent captions:")
    assert "introduce" not in message
    assert conversation == "chatgpt.com/c/abc"  # bound for the session and checked on every send
    assert not c._busy


def test_duplicate_is_skipped_then_forced_by_second_press(controller):
    c = controller
    c.settings.send_mode = "latest_question"
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("When did you start learning Python?", "Sarah")])
    _press(c)
    _press(c)
    assert len(c.chatgpt.sent) == 1  # same question: skipped
    _press(c)
    assert len(c.chatgpt.sent) == 2  # pressed again: user wants it sent


def test_press_while_busy_is_ignored(controller):
    c = controller
    c._busy = True
    c.buffer.update([CaptionBlock("How many years have you worked there?", "Sarah")])
    _press(c)
    assert c.chatgpt.sent == []


def test_test_mode_never_targets_real_chatgpt(tmp_path):
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    c = AppController(app, SettingsStore(tmp_path / "s.json"), simulate=True, fake_ai=True)
    try:
        assert c.target_override == "api"
    finally:
        c.engine.shutdown()


def test_ctrl_enter_sends_original_captions_of_last_30_seconds(controller):
    c = controller
    c.settings.send_mode = "recent_captions"
    assert c.settings.recent_caption_seconds == 30
    c.buffer.update([CaptionBlock("Your? The API part? Tell me about your testing strategy.", "You")])
    _press(c)
    message = c.chatgpt.sent[0][0]
    lines = _lines(message)
    assert lines[0] == "Recent captions:"
    assert lines[1] == "You: Your? The API part? Tell me about your testing strategy."
    assert lines[2].startswith("If the interviewer is waiting for an answer")


def test_new_words_in_window_are_not_treated_as_duplicate(controller):
    c = controller
    c.settings.send_mode = "recent_captions"
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("Please introduce yourself.", "Sarah")])
    _press(c)
    c.buffer.update([CaptionBlock("Please introduce yourself. Tell me about your experience.", "Sarah")])
    _press(c)
    assert len(c.chatgpt.sent) == 2  # overlapping window but new words: sent
    _press(c)
    assert len(c.chatgpt.sent) == 2  # nothing new: skipped


def test_ctrl_enter_sends_last_three_screen_lines(controller):
    c = controller
    c.settings.send_mode = "screen_lines"
    assert c.settings.screen_line_count == 3
    c.worker.last_page_blocks = [CaptionBlock("Nice to meet you.", "Sarah"),
                                 CaptionBlock("Tell me about your experience.", "Sarah")]
    c.worker.last_screen_lines = [("Sarah", "Nice to meet you."), ("You", "Yes,"), ("You", "nice to meet you too."),
                                  ("Sarah", "Tell me about your "), ("Sarah", "experience.")]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = _lines(c.chatgpt.sent[0][0])
    assert lines[0] == "Recent captions:"
    assert lines[1:3] == ["You: nice to meet you too.", "Sarah: Tell me about your experience."]
    assert lines[3].startswith("If the interviewer is waiting for an answer")
    assert len(lines) == 4  # header, 2 caption lines, instruction


def test_interview_setup_uses_english_answer_style(controller):
    c = controller
    sent = []
    c._send_to_chatgpt = lambda message, sent_text="": sent.append(message)
    c.prime_chatgpt()
    assert "## Answer style\nI will share my resume and the job description." in sent[0]
    assert "★ System Design Interviews" in sent[0]
    assert "Japanese" not in sent[0] and "furigana" not in sent[0]


def test_screen_lines_estimated_without_line_positions(controller):
    c = controller  # Live Captions / OCR: no line geometry, so lines are estimated (~80 English letters)
    c.settings.send_mode = "screen_lines"
    c.worker.last_page_blocks = [CaptionBlock("word " * 100, None)]
    c.worker.last_screen_lines = None
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    # 16 words per 80-letter line, broken between words; the last 3 lines are 16 + 16 + 4 words
    assert c.chatgpt.sent[0][0].splitlines()[2] == " ".join(["word"] * 36)


def test_screen_lines_estimated_for_cjk_captions(controller):
    c = controller  # CJK captions still work: one CJK character is a full column (~40 per line)
    c.settings.send_mode = "screen_lines"
    c.worker.last_page_blocks = [CaptionBlock("あ" * 200, None)]
    c.worker.last_screen_lines = None
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    assert c.chatgpt.sent[0][0].splitlines()[2] == "あ" * 120


def test_ctrl_enter_sends_last_three_sentences(controller):
    c = controller
    c.settings.send_mode = "last_sentences"
    assert c.settings.last_sentence_count == 3
    c.worker.last_page_blocks = [
        CaptionBlock("Nice to meet you. Please introduce yourself.", "Sarah"),
        CaptionBlock("Hi, my name is Alex. Nice to meet you.", "You"),
        CaptionBlock("Thank you. Tell me about your experience.", "Sarah"),
    ]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = _lines(c.chatgpt.sent[0][0])
    assert lines[0] == "Recent captions:"
    assert lines[1:3] == ["You: Nice to meet you.", "Sarah: Thank you. Tell me about your experience."]
    assert lines[3].startswith("If the interviewer is waiting for an answer")


def test_ctrl_enter_sends_all_captions_on_the_meet_page(controller):
    c = controller
    c.settings.send_mode = "page_captions"
    c.worker.last_page_blocks = [
        CaptionBlock("Nice to meet you. Please introduce yourself.", "Sarah"),
        CaptionBlock("Hi, my name is Alex Chen.", "You"),
        CaptionBlock("Tell me about your experience.", "Sarah"),
    ]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = _lines(c.chatgpt.sent[0][0])
    assert lines[0] == "Recent captions:"
    assert lines[1:4] == ["Sarah: Nice to meet you. Please introduce yourself.", "You: Hi, my name is Alex Chen.",
                          "Sarah: Tell me about your experience."]
    assert lines[4].startswith("If the interviewer is waiting for an answer")


def test_page_captions_nothing_seen_yet(controller):
    c = controller
    c.worker.last_page_blocks = []
    _press(c)
    assert c.chatgpt.sent == []


# ------------------------------------------------------- Chrome not answering
@pytest.fixture
def stuck_chrome(monkeypatch):
    """One Chrome window whose address bar never answers (seen in real use: the app froze at startup)."""
    import threading

    from app.capture import chrome_detector as cd
    release = threading.Event()
    monkeypatch.setattr(cd, "IS_WINDOWS", True)
    monkeypatch.setattr(cd, "URL_TIMEOUT_S", 0.2)
    monkeypatch.setattr(cd, "_url_reads", {})
    monkeypatch.setattr(cd, "_read_chrome_url_uia", lambda hwnd: release.wait(20) and "" or "")
    yield cd
    release.set()


def test_unanswered_address_read_times_out_and_is_not_piled_up(stuck_chrome):
    import threading
    import time
    t0 = time.monotonic()
    for _ in range(3):
        with pytest.raises(stuck_chrome.ChromeNotResponding):
            stuck_chrome.read_chrome_url(77, 0.2)
    assert time.monotonic() - t0 < 2
    assert stuck_chrome.chrome_unresponsive()
    assert sum(t.name == "ChromeUrl" for t in threading.enumerate()) == 1


def test_window_search_does_not_block_the_gui(controller, stuck_chrome, monkeypatch):
    import time

    import app.controller as ctl

    def slow_search():
        with pytest.raises(stuck_chrome.ChromeNotResponding):
            stuck_chrome.read_chrome_url(77, 0.3)
        return []
    monkeypatch.setattr(ctl, "find_chatgpt_windows", slow_search)
    t0 = time.monotonic()
    controller.refresh_chatgpt_windows()
    assert time.monotonic() - t0 < 0.1
    _spin(700)
    assert "Chrome is not responding" in controller.dashboard.error_label.text()
    assert not controller._finding_windows


def test_nothing_is_sent_when_the_conversation_cannot_be_checked(controller, stuck_chrome):
    from app.chatgpt.bridge import ChatGPTBridge
    c = controller
    target = ChatGPTWindow(77, "ChatGPT - Google Chrome", "chrome")
    c.chatgpt = ChatGPTBridge(win=object(), finder=lambda: [target])
    c.buffer.update([CaptionBlock("How many years have you worked there?", "Sarah")])
    _press(c)
    assert "Chrome is not responding" in c.dashboard.error_label.text()
    assert c._bound is None and not c._busy and not c._chatgpt_busy
    res = c.chatgpt.send(77, 0, False, True, expected_conversation="chatgpt.com/c/abc", message="x")
    assert not res.ok and "Nothing was sent" in res.message


# ------------------------------------------------------------------- closing
@pytest.mark.parametrize("which", ["dashboard", "window"])
def test_closing_a_window_quits_the_app_once(controller, which):
    from types import SimpleNamespace
    c = controller
    quits = []
    c.app = SimpleNamespace(quit=lambda: quits.append(1))
    getattr(c, which).show()
    getattr(c, which).close()
    c.dashboard.close()
    _spin(50)
    assert quits == [1]


def test_shutdown_closes_every_window_and_the_tray_icon(controller):
    from types import SimpleNamespace
    c = controller
    hidden = []
    c._tray = SimpleNamespace(hide=lambda: hidden.append(1))
    c.worker.join = lambda t=None: None  # never started in this test
    c.dashboard.show()
    c.window.show()
    c.shutdown()
    assert hidden == [1]
    assert not c.dashboard.isVisible() and not c.window.isVisible()


# ----------------------------------------------------------------- test mode
def test_test_mode_never_pastes_into_chatgpt(tmp_path):
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    s = store.load()
    s.caption_min_wait_ms = s.caption_settle_ms = 0
    s.confirm_conversation = False
    s.captions_folder = str(tmp_path / "caps")
    store.save(s)
    c = AppController(app, store, simulate=True, fake_ai=True)
    c.chatgpt = FakeBridge()
    try:
        c.buffer.update([CaptionBlock("What is a closure?", "Sarah")])
        _press(c)
        first = c.engine.current_id
        c.regenerate()                   # Ctrl+Shift+R: a new fake answer, no paste
        assert c.engine.current_id != first
        c.prime_chatgpt()                # "Send interview setup to ChatGPT"
        assert "Test mode" in c.dashboard.send_label.text()
        c._last_ask = 0
        c.send_question_to_chatgpt()     # Ctrl+Shift+Enter
        _spin()
        assert c.chatgpt.sent == []
    finally:
        c.engine.shutdown()


# ------------------------------------------------------------- new interview
def _read(c, text, speaker="Sarah"):
    from app.capture.base import CaptureResult
    c.worker._handle_result(CaptureResult(blocks=[CaptionBlock(text, speaker)], screen_lines=[(speaker, text)],
                                          source_ok=True, captions_visible=True))


def test_new_interview_never_sends_the_previous_question(controller):
    c = controller
    c.dupes.min_interval_s = 0
    _read(c, "Why did you leave your last job?")
    _press(c)
    assert len(c.chatgpt.sent) == 1
    c.start_new_interview()
    _read(c, "Why did you leave your last job?")  # still on screen
    _press(c)
    c._last_ask = 0
    c.regenerate()                                # Ctrl+Shift+R
    _spin()
    assert len(c.chatgpt.sent) == 1
    assert "No captions captured yet" in c.dashboard.error_label.text()
    _read(c, "Why did you leave your last job? Please introduce yourself.")  # same caption block grew
    _press(c)
    assert len(c.chatgpt.sent) == 2
    assert c.chatgpt.sent[1][0].splitlines()[2] == "Sarah: Please introduce yourself."
    assert [p.text for p in c.buffer.all_paragraphs()] == ["Please introduce yourself."]


# ------------------------------------------------- everything new since the last send
def _message(c, i=-1):
    head, captions, _ = c.chatgpt.sent[i][0].split('"""')
    return head.strip(), captions.strip()


def test_ctrl_enter_sends_everything_new_since_the_last_send(controller):
    c = controller
    c.dupes.min_interval_s = 0
    assert c.settings.send_mode == "new_captions"
    a = CaptionBlock("We use React. The team likes React.", "Sarah")
    c.buffer.update([a])
    _press(c)
    assert _message(c) == ("Captions so far:", "Sarah: We use React. The team likes React.")
    more = CaptionBlock(a.text + " Why do you like React?", "Sarah")
    c.buffer.update([more])
    _press(c)
    assert _message(c) == ("New captions since my last message:", "Sarah: Why do you like React?")
    _press(c)
    _press(c)
    assert len(c.chatgpt.sent) == 2 and "Nothing new" in c.dashboard.send_label.text()
    c.buffer.update([more, CaptionBlock("Because it is simple.", "You"), CaptionBlock("How does it scale?", "Sarah")])
    _press(c)
    assert _message(c)[1] == "You: Because it is simple.\nSarah: How does it scale?"


def test_failed_paste_keeps_the_bookmark(controller):
    c = controller
    c.dupes.min_interval_s = 0
    works = c.chatgpt.send
    c.chatgpt.send = lambda *a, **k: SendResult(False, "Focus left ChatGPT")
    c.buffer.update([CaptionBlock("What is a closure?", "Sarah")])
    _press(c)
    c.chatgpt.send = works
    c.buffer.update([CaptionBlock("What is a closure? Take your time.", "Sarah")])
    _press(c)
    assert _message(c) == ("Captions so far:", "Sarah: What is a closure? Take your time.")


def test_resend_after_a_failed_paste_moves_the_bookmark(controller):
    c = controller
    c.dupes.min_interval_s = 0
    works = c.chatgpt.send
    c.chatgpt.send = lambda *a, **k: SendResult(False, "Focus left ChatGPT")
    c.buffer.update([CaptionBlock("What is a closure?", "Sarah")])
    _press(c)
    c.chatgpt.send = works
    c.regenerate()
    _spin()
    assert len(c.chatgpt.sent) == 1
    _press(c)
    assert len(c.chatgpt.sent) == 1  # nothing new


def test_another_conversation_gets_the_whole_interview(controller):
    c = controller
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("We build payment systems.", "Sarah")])
    _press(c)
    c.chatgpt.current_conversation = lambda w: "chatgpt.com/c/other"
    c._choose_chatgpt_window(42)
    c.buffer.update([CaptionBlock("We build payment systems. What did you build?", "Sarah")])
    _press(c)
    assert c.chatgpt.sent[1][1] == "chatgpt.com/c/other"
    assert _message(c) == ("Captions so far:", "Sarah: We build payment systems. What did you build?")
    c.chatgpt.current_conversation = lambda w: "chatgpt.com/c/abc"  # back to the first chat
    c._choose_chatgpt_window(42)
    _press(c)
    assert _message(c) == ("New captions since my last message:", "Sarah: What did you build?")


# ------------------------------------------------- new chat that gets its address later
NEW_ID = "chatgpt.com/c/6b0f1c2a-1111-83ea-a8fd-0123456789ab"
OLD_ID = "chatgpt.com/c/11111111-1111-83ea-a8fd-0123456789ab"
OTHER_ID = "chatgpt.com/c/22222222-2222-83ea-a8fd-0123456789ab"


class NewChat(FakeBridge):
    """As on the real page: chatgpt.com, after the first message a temporary /c/local-... address
    for ``temporary_reads`` reads, then the final /c/<uuid>."""

    def __init__(self, new_id_after_send=NEW_ID, temporary_reads=0):
        super().__init__()
        self.temporary_reads = temporary_reads
        self.shows, self.new_id = "chatgpt.com", new_id_after_send

    def current_conversation(self, window):
        if self.shows == self.new_id and self.temporary_reads > 0:
            self.temporary_reads -= 1
            return "chatgpt.com/c/local-chat-33333333-3333-83ea-a8fd-0123456789ab"
        return self.shows

    def send(self, hwnd, meeting_hwnd, auto_send, restore_focus, expected_conversation="", message=""):
        if expected_conversation != self.shows:
            return SendResult(False, f"The ChatGPT window now shows a different conversation ({self.shows})")
        res = super().send(hwnd, meeting_hwnd, auto_send, restore_focus, expected_conversation, message)
        if self.shows == "chatgpt.com" and self.new_id:
            self.shows = self.new_id
        return res


@pytest.mark.parametrize("poll_s, temporary_reads", [(0.05, 0), (0.05, 3), (30, 0)])  # 30: found by the next Ctrl+Enter
def test_new_chat_is_followed_when_it_gets_its_address(controller, poll_s, temporary_reads):
    c = controller
    c.chatgpt, c.NEW_CHAT_POLL_S = NewChat(temporary_reads=temporary_reads), poll_s
    c.buffer.update([CaptionBlock("How many years have you worked there?", "Sarah")])
    _press(c)
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("How many years have you worked there? And why did you leave them?", "Sarah")])
    _press(c)
    assert [conv for _, conv in c.chatgpt.sent] == ["chatgpt.com", NEW_ID]
    assert "How many years" not in c.chatgpt.sent[1][0]  # the bookmark moved along: only the new words
    assert "why did you leave" in c.chatgpt.sent[1][0]
    assert c._bound == (42, NEW_ID) and not c._busy


def test_setup_message_in_a_new_chat_is_followed_too(controller):
    c = controller
    c.chatgpt, c.NEW_CHAT_POLL_S = NewChat(), 0.05
    c.prime_chatgpt()
    _spin()
    assert c._bound == (42, NEW_ID)


def test_another_chat_opened_later_is_not_taken_over(controller):
    """Long after our paste (or without one), a chat with an id may be a different one: ask."""
    c = controller
    c.chatgpt, c.NEW_CHAT_POLL_S, c.NEW_CHAT_FOLLOW_S = NewChat(new_id_after_send=""), 0.05, 0.1
    c.buffer.update([CaptionBlock("How many years have you worked there?", "Sarah")])
    _press(c)
    c.chatgpt.shows = OLD_ID
    asked = []
    c._confirm_conversation = lambda: asked.append(c._bound)  # the question box; None = "No"
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("How many years have you worked there? And why did you leave them?", "Sarah")])
    _press(c)
    assert asked == [None] and len(c.chatgpt.sent) == 1 and not c._busy


def test_confirmed_chat_with_an_address_is_never_followed(controller):
    c = controller
    c.chatgpt = NewChat()
    c.chatgpt.shows = OLD_ID
    c.buffer.update([CaptionBlock("How many years have you worked there?", "Sarah")])
    _press(c)
    c.chatgpt.shows = OTHER_ID
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("How many years have you worked there? And why did you leave them?", "Sarah")])
    _press(c)
    assert len(c.chatgpt.sent) == 1 and c._bound[1] == OLD_ID
    assert "different conversation" in c.dashboard.error_label.text()
