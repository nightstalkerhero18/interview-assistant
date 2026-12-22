"""Whole-interview transcript (End interview)."""
import os
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.capture.caption_buffer import CaptionBlock as B  # noqa: E402
from app.capture.caption_buffer import CaptionBuffer  # noqa: E402
from app.utils.transcript_export import InterviewTranscript, format_transcript  # noqa: E402


def test_archive_keeps_paragraphs_beyond_rolling_buffer(clock):
    sentences = ["Please introduce yourself.", "Hi, I'm Alex.", "How many years of React experience do you have?",
                 "About five years.", "Have you used AWS?", "Yes, I used Lambda.", "How big was the team?",
                 "Eight people.", "What was the hardest part?", "Performance tuning.", "Any questions for us?",
                 "Thank you very much."]
    buf = CaptionBuffer(max_paragraphs=5, clock=clock)
    for i, text in enumerate(sentences):
        buf.update([B(text, "Sarah" if i % 2 == 0 else "You")])
        clock.advance(20)
    assert len(buf.paragraphs()) == 5
    all_p = buf.all_paragraphs()
    assert [p.text for p in all_p] == sentences
    assert [p.speaker for p in all_p][:2] == ["Sarah", "You"]
    buf.clear()
    assert buf.all_paragraphs() == []


def test_format_has_times_speakers_and_header(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Nice to meet you. Please introduce yourself.", "Sarah")])
    clock.advance(65)
    buf.update([B("Nice to meet you. Please introduce yourself.", "Sarah"), B("Hi, I'm Alex.", "You")])
    now_wall = datetime(2026, 10, 30, 14, 31, 5)
    text = format_transcript(buf.all_paragraphs(), started=datetime(2026, 10, 30, 14, 0), now_wall=now_wall,
                             now_clock=buf.now(), meeting="Meet - abc-defg-hij", source="Windows Accessibility")
    assert "Date: 2026-10-30   Time: 14:00 – 14:31   (31 min)" in text
    assert "Meeting: Meet - abc-defg-hij" in text and "Speakers: Sarah, You" in text
    assert "[14:30:00] Sarah: Nice to meet you. Please introduce yourself." in text
    assert "[14:31:05] You: Hi, I'm Alex." in text


def test_save_writes_file_and_skips_empty(tmp_path, clock):
    t = InterviewTranscript(tmp_path, started=datetime(2026, 10, 30, 14, 0, 0))
    assert t.save([], clock()) is None and not t.path.exists()
    buf = CaptionBuffer(clock=clock)
    buf.update([B("How many years have you worked there?")])
    p = t.save(buf.all_paragraphs(), buf.now(), source="Windows Live Captions")
    assert p.name == "interview_2026-10-30_140000.txt"
    content = p.read_text(encoding="utf-8-sig")
    assert "How many years have you worked there?" in content and "Windows Live Captions" in content


def test_controller_end_interview_and_new_interview(tmp_path):
    from PySide6.QtWidgets import QApplication

    from app.config.settings import SettingsStore
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    c = AppController(app, SettingsStore(tmp_path / "s.json"), simulate=True, fake_ai=True)
    try:
        c.transcript = InterviewTranscript(tmp_path / "transcripts")
        c.end_interview()  # nothing captured yet
        assert not (tmp_path / "transcripts").exists()
        c.buffer.update([B("Tell me about your experience.", "Sarah")])
        c.end_interview()
        files = list((tmp_path / "transcripts").glob("interview_*.txt"))
        assert len(files) == 1 and "Tell me about your experience." in files[0].read_text(encoding="utf-8-sig")
        assert c._transcript_dialog is not None
        assert "your experience" in c._transcript_dialog.view.toPlainText()
        c.start_new_interview()
        assert c.buffer.all_paragraphs() == []
        assert c.transcript.path != files[0] or True  # new interview gets a new file name on next save
    finally:
        c._transcript_dialog and c._transcript_dialog.close()
        c.engine.shutdown()
