"""Whole-interview transcript: built from all caption paragraphs, saved locally only."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.capture.caption_buffer import Paragraph
from app.utils.caption_log import app_documents_folder


def default_transcripts_folder() -> Path:
    return app_documents_folder() / "transcripts"


def format_transcript(paragraphs: list[Paragraph], *, started: datetime, now_wall: datetime,
                      now_clock: float, meeting: str = "", source: str = "") -> str:
    """Readable transcript: one "[HH:MM:SS] Speaker: text" line per paragraph.

    Paragraph times come from the buffer's monotonic clock; ``now_wall``/``now_clock``
    (taken at the same moment) convert them to wall-clock times.
    """
    def wall(t: float) -> datetime:
        return now_wall - timedelta(seconds=now_clock - t)

    lines = []
    for p in paragraphs:
        text = p.text.strip()
        if not text:
            continue
        who = f"{p.speaker}: " if p.speaker else ""
        lines.append(f"[{wall(p.started):%H:%M:%S}] {who}{text}")
    speakers = sorted({p.speaker for p in paragraphs if p.speaker})
    header = [
        "Interview transcript",
        f"Date: {started:%Y-%m-%d}   Time: {started:%H:%M} – {now_wall:%H:%M}"
        f"   ({int((now_wall - started).total_seconds() // 60)} min)",
    ]
    if meeting:
        header.append(f"Meeting: {meeting}")
    if source:
        header.append(f"Captions: {source} (automatic speech recognition; may contain errors)")
    if speakers:
        header.append("Speakers: " + ", ".join(speakers))
    header.append(f"Paragraphs: {len(lines)}")
    return "\n".join(header) + "\n" + "-" * 60 + "\n\n" + "\n\n".join(lines) + "\n"


class InterviewTranscript:
    """One file per interview; rewritten in full on each save (autosave, End interview, quit)."""

    def __init__(self, folder: str | Path = "", started: datetime | None = None):
        self.folder = Path(folder) if folder else default_transcripts_folder()
        self.started = started or datetime.now()
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.folder / f"interview_{self.started:%Y-%m-%d_%H%M%S}.txt"

    def save(self, paragraphs: list[Paragraph], now_clock: float, meeting: str = "", source: str = "",
             now_wall: datetime | None = None) -> Path | None:
        """Write the transcript. Returns None (and writes nothing) when there are no captions."""
        if not any(p.text.strip() for p in paragraphs):
            return None
        text = format_transcript(paragraphs, started=self.started, now_wall=now_wall or datetime.now(),
                                 now_clock=now_clock, meeting=meeting, source=source)
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8-sig")  # BOM: Notepad shows accented and non-Latin text correctly
            tmp.replace(self.path)
        return self.path


def monotonic_now() -> float:
    return time.monotonic()
