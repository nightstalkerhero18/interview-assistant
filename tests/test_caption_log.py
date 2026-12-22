from datetime import datetime

from app.capture.caption_buffer import CapturedQuestion
from app.utils.caption_log import CaptionFileWriter


def test_appends_entries_to_daily_file(tmp_path):
    times = iter([datetime(2026, 10, 23, 22, 0, 0),  # session start
                  datetime(2026, 10, 23, 22, 15, 3), datetime(2026, 10, 23, 22, 16, 40),
                  datetime(2026, 10, 24, 9, 0, 0)])
    w = CaptionFileWriter(tmp_path / "caps", clock=lambda: next(times))
    p1 = w.append(CapturedQuestion("Priya: How does memoization work?", []), "api")
    p2 = w.append(CapturedQuestion("You: Okay, okay. What's your name, José?", [], context="Priya: hello"), "chatgpt")
    p3 = w.append(CapturedQuestion("Next day question", []), "both")
    assert p1 == p2 == tmp_path / "caps" / "captions_2026-10-23.txt"
    assert p3.name == "captions_2026-10-24.txt"
    text = p1.read_text(encoding="utf-8")
    assert text.index("[2026-10-23 22:15:03]  → AI answer window") < text.index("How does memoization work?")
    assert "[2026-10-23 22:16:40]  → ChatGPT" in text
    assert "What's your name, José?" in text and "(earlier) Priya: hello" in text
    assert text.count("[2026-10-23") == 2


def test_default_folder_used_when_empty():
    w = CaptionFileWriter("")
    assert w.folder.name == "captions" and w.folder.parent.name == "MeetAIAssistant"


def test_transcript_file_is_rewritten_not_appended(tmp_path):
    times = iter([datetime(2026, 10, 24, 9, 0, 0), datetime(2026, 10, 24, 9, 5, 0), datetime(2026, 10, 24, 9, 9, 0)])  # start, 2 writes
    w = CaptionFileWriter(tmp_path, clock=lambda: next(times))
    w.write_transcript("Priya: Hello?\nYou: Hi.")
    p = w.write_transcript("Priya: Hello?\nYou: Hi.\nPriya: How old are you?")
    assert p.name == "transcript_2026-10-24_090000.txt"
    text = p.read_text(encoding="utf-8")
    assert text.count("Priya: Hello?") == 1 and "You: Hi." in text and "How old are you?" in text
    assert "updated 2026-10-24 09:09:00" in text


def test_press_without_captions_is_recorded(tmp_path):
    w = CaptionFileWriter(tmp_path, clock=lambda: datetime(2026, 10, 24, 17, 20, 0))
    p = w.append_note("Ctrl+Enter pressed, but no captions were captured.", "chatgpt")
    assert "[2026-10-24 17:20:00]  → ChatGPT\n(Ctrl+Enter pressed, but no captions were captured.)" in \
        p.read_text(encoding="utf-8")
