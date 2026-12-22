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


def _press(c):
    c._last_ask = 0
    c.ask()
    _spin()


def test_ctrl_enter_sends_latest_question_in_spec_format(controller):
    c = controller
    c.settings.send_mode = "latest_question"
    assert c.settings.answer_target == "chatgpt"
    c.buffer.update([CaptionBlock("あなたの自己紹介してください。 はい、結構です。 あなたはフルスタックエンジニアで "
                                  "何年ぐらい働いていますか？", "田中")])
    _press(c)
    assert len(c.chatgpt.sent) == 1
    message, conversation = c.chatgpt.sent[0]
    assert message.splitlines()[1] == "あなたはフルスタックエンジニアで 何年ぐらい働いていますか？"
    assert message.startswith("Interviewer's latest question (live Google Meet captions;")
    assert "自己紹介" not in message
    assert conversation == "chatgpt.com/c/abc"  # bound for the session and checked on every send
    assert not c._busy


def test_duplicate_is_skipped_then_forced_by_second_press(controller):
    c = controller
    c.settings.send_mode = "latest_question"
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("いつから日本語を習いましたか？", "田中")])
    _press(c)
    _press(c)
    assert len(c.chatgpt.sent) == 1  # same question: skipped
    _press(c)
    assert len(c.chatgpt.sent) == 2  # pressed again: user wants it sent


def test_press_while_busy_is_ignored(controller):
    c = controller
    c._busy = True
    c.buffer.update([CaptionBlock("何年ぐらい働いていますか？", "田中")])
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
    c.buffer.update([CaptionBlock("あなたの？ 愛知加圧の？ 経験について教えてください。", "You")])
    _press(c)
    message = c.chatgpt.sent[0][0]
    lines = message.splitlines()
    assert lines[0].startswith("Original Google Meet captions from the last 30 seconds")
    assert lines[1] == "You: あなたの？ 愛知加圧の？ 経験について教えてください。"
    assert lines[2].startswith("Answer the interviewer's latest question")


def test_new_words_in_window_are_not_treated_as_duplicate(controller):
    c = controller
    c.settings.send_mode = "recent_captions"
    c.dupes.min_interval_s = 0
    c.buffer.update([CaptionBlock("自己紹介してください。", "田中")])
    _press(c)
    c.buffer.update([CaptionBlock("自己紹介してください。 経験について教えてください。", "田中")])
    _press(c)
    assert len(c.chatgpt.sent) == 2  # overlapping window but new words: sent
    _press(c)
    assert len(c.chatgpt.sent) == 2  # nothing new: skipped


def test_ctrl_enter_sends_last_three_screen_lines_by_default(controller):
    c = controller
    assert (c.settings.send_mode, c.settings.screen_line_count) == ("screen_lines", 3)
    c.worker.last_page_blocks = [CaptionBlock("はじめまして。", "田中"), CaptionBlock("経験について教えてください。", "田中")]
    c.worker.last_screen_lines = [("田中", "はじめまして。"), ("You", "はい、"), ("You", "よろしく。"),
                                  ("田中", "経験について教え"), ("田中", "てください。")]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = c.chatgpt.sent[0][0].splitlines()
    assert lines[0].startswith("The last 3 caption lines on screen")
    assert lines[1:3] == ["You: よろしく。", "田中: 経験について教えてください。"]
    assert lines[3].startswith("Answer the interviewer's latest question")
    # on by default: tiny reading above the kanji, through ChatGPT's LaTeX rendering
    assert lines[4].startswith("Add furigana above the kanji")
    assert r"\(\overset{\tiny\text{けいけん}}{\text{経験}}\)" in lines[4]
    c.settings.furigana_style = "parentheses"
    from app.capture.caption_buffer import CapturedQuestion
    assert "経験（けいけん）" in c._chatgpt_message(CapturedQuestion("田中: 何年ですか？", [])).splitlines()[-1]


def test_furigana_can_be_turned_off(controller):
    c = controller
    c.settings.furigana = False
    c.worker.last_page_blocks = [CaptionBlock("経験について教えてください。", "田中")]
    c.worker.last_screen_lines = [("田中", "経験について教えてください。")]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    msg = c.chatgpt.sent[0][0]
    assert "furigana" not in msg and msg.splitlines()[-1].startswith("Answer the interviewer's")


def test_interview_setup_asks_for_furigana(controller):
    c = controller
    sent = []
    c._send_to_chatgpt = lambda message, sent_text="": sent.append(message)
    c.prime_chatgpt()
    assert "Add furigana above the kanji" in sent[0]
    c.settings.furigana = False
    c.prime_chatgpt()
    assert "furigana" not in sent[1]


def test_screen_lines_estimated_without_line_positions(controller):
    c = controller  # Live Captions / OCR: no line geometry, so lines are estimated (~40 wide chars)
    c.worker.last_page_blocks = [CaptionBlock("あ" * 200, None)]
    c.worker.last_screen_lines = None
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    assert c.chatgpt.sent[0][0].splitlines()[1] == "あ" * 120


def test_ctrl_enter_sends_last_three_sentences(controller):
    c = controller
    c.settings.send_mode = "last_sentences"
    assert c.settings.last_sentence_count == 3
    c.worker.last_page_blocks = [
        CaptionBlock("はじめまして。 あなたの自己紹介してください。", "田中"),
        CaptionBlock("はい、新と申します。 よろしくお願いします。", "You"),
        CaptionBlock("ありがとうございます。 経験について教えてください。", "田中"),
    ]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = c.chatgpt.sent[0][0].splitlines()
    assert lines[0].startswith("The last 3 caption sentences")
    assert lines[1:3] == ["You: よろしくお願いします。", "田中: ありがとうございます。 経験について教えてください。"]
    assert lines[3].startswith("Answer the interviewer's latest question")


def test_ctrl_enter_sends_all_captions_on_the_meet_page(controller):
    c = controller
    c.settings.send_mode = "page_captions"
    c.worker.last_page_blocks = [
        CaptionBlock("はじめまして。 あなたの自己紹介してください。", "田中"),
        CaptionBlock("はい、新公明と申します。", "You"),
        CaptionBlock("経験について教えてください。", "田中"),
    ]
    c.buffer.update(c.worker.last_page_blocks)
    _press(c)
    lines = c.chatgpt.sent[0][0].splitlines()
    assert lines[0].startswith("All captions currently shown on the Google Meet page")
    assert lines[1:4] == ["田中: はじめまして。 あなたの自己紹介してください。", "You: はい、新公明と申します。",
                          "田中: 経験について教えてください。"]
    assert lines[4].startswith("Answer the interviewer's latest question")


def test_page_captions_nothing_seen_yet(controller):
    c = controller
    c.worker.last_page_blocks = []
    _press(c)
    assert c.chatgpt.sent == []
