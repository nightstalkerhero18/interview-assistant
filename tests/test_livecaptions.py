"""Windows Live Captions source (UIA reads replaced by fakes)."""
from app.ai.prompt_builder import build_chatgpt_question
from app.capture.caption_buffer import CaptionBlock, CaptionBuffer, CapturedQuestion
from app.capture.livecaptions_capture import LiveCaptionsSource, lines_to_block


def test_not_running():
    res = LiveCaptionsSource(window_finder=lambda: 0, text_reader=lambda h: (None, None)).read()
    assert not res.source_ok and "Win + Ctrl + L" in res.message


def test_idle_shows_ready_message():
    src = LiveCaptionsSource(window_finder=lambda: 7,
                             text_reader=lambda h: (None, "Ready to caption in Japanese (Japan)"))
    res = src.read()
    assert res.source_ok and not res.captions_visible and res.blocks == []
    assert res.message == "Ready to caption in Japanese (Japan)"


def test_caption_text_becomes_one_unlabelled_block():
    src = LiveCaptionsSource(window_finder=lambda: 7,
                             text_reader=lambda h: ("はじめまして。\r\nあなたの自己紹介を\nしてください。", None))
    res = src.read()
    assert res.captions_visible
    assert res.blocks == [CaptionBlock("はじめまして。 あなたの自己紹介を してください。", None)]


def test_reader_error_is_recoverable():
    def boom(h):
        raise OSError("element not available")
    res = LiveCaptionsSource(window_finder=lambda: 7, text_reader=boom).read()
    assert res.source_ok and not res.blocks


def test_rolling_live_caption_text_merges_into_one_paragraph(clock):
    """Live Captions shows a rolling window: older lines drop off the top as new ones appear."""
    buf = CaptionBuffer(clock=clock)
    for shown in ["自己紹介をしてください。", "自己紹介をしてください。 経験について",
                  "経験について教えてください。 何年ですか？"]:
        buf.update(lines_to_block(shown))
        clock.advance(0.3)
    assert [p.text for p in buf.paragraphs()] == ["自己紹介をしてください。 経験について教えてください。 何年ですか？"]


def test_messages_name_live_captions_as_the_source():
    q = CapturedQuestion(text="経験について教えてください。", paragraphs=[])
    page = build_chatgpt_question(q, page_captions=True, live_captions=True)
    assert page.startswith("Captions currently shown in Windows Live Captions")
    assert "no speaker names" in page and "Google Meet" not in page
    recent = build_chatgpt_question(q, recent_seconds=30, live_captions=True)
    assert recent.startswith("Captions from the last 30 seconds in Windows Live Captions")
    latest = build_chatgpt_question(q, live_captions=True)
    assert latest.startswith("Interviewer's latest question (Windows Live Captions")


def test_worker_reads_live_captions_without_a_meet_window():
    import time
    from app.capture.capture_worker import CaptureWorker
    from app.config.settings import Settings
    from app.utils.performance import PerfTracker
    s = Settings(capture_interval_ms=50, capture_mode="livecaptions")
    statuses = []
    w = CaptureWorker(s, CaptionBuffer(), PerfTracker(), on_status=statuses.append,
                      source_factory=lambda m: LiveCaptionsSource(lambda: 7, lambda h: ("何年ですか？", None)))
    assert w._initial_method() == "livecaptions"
    w.start()
    time.sleep(0.4)
    w.stop()
    w.join(2)
    assert [b.text for b in w.last_page_blocks] == ["何年ですか？"]
    assert any(st.state == "receiving" for st in statuses)


def test_screen_lines_read_once_per_text_change():
    texts = iter(["本日は。", "本日は。", "本日はありがとうございます。経験について教えてください。"])
    calls = []

    def lines(text):
        calls.append(text)
        cut = text.find("経験")  # stands in for where the window wraps the text
        return [(None, text[:cut]), (None, text[cut:])] if cut > 0 else [(None, text)]

    src = LiveCaptionsSource(window_finder=lambda: 7, text_reader=lambda h: (next(texts), None), line_reader=lines)
    assert src.read().screen_lines == [(None, "本日は。")]
    assert src.read().screen_lines == [(None, "本日は。")]   # unchanged text: not read again
    res = src.read()
    assert len(calls) == 2 and res.screen_lines[-1] == (None, "経験について教えてください。")
    from app.capture.screen_lines import screen_lines_question
    q = screen_lines_question(res.screen_lines, 1)
    assert build_chatgpt_question(q, screen_lines=1, live_captions=True).splitlines()[:2] == [
        "The last 1 caption lines on screen (Windows Live Captions (on-device speech recognition of the "
        "meeting audio; may contain transcription errors; no speaker names)):", "経験について教えてください。"]


def test_screen_lines_failure_falls_back_to_none():
    def boom(text):
        raise OSError("gone")
    src = LiveCaptionsSource(window_finder=lambda: 7, text_reader=lambda h: ("本日は。", None), line_reader=boom)
    res = src.read()
    assert res.blocks and res.screen_lines is None  # controller then estimates the lines
    src._line_reader = lambda text: [(None, text)]
    assert src.read().screen_lines == [(None, "本日は。")]  # retried although the text is unchanged
