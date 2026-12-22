"""Saves each captured question (Ctrl+Enter) to a daily UTF-8 text file.

This is a user-requested record, separate from the application log, which
never contains caption text.
"""
from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from app.capture.caption_buffer import CapturedQuestion

log = logging.getLogger(__name__)

TARGET_LABELS = {"api": "AI answer window", "chatgpt": "ChatGPT", "both": "AI answer window + ChatGPT"}


def app_documents_folder() -> Path:
    docs = Path(os.path.expanduser("~")) / "Documents"
    base = docs if docs.is_dir() else Path(os.environ.get("APPDATA", Path.home()))
    return base / "MeetAIAssistant"


def default_captions_folder() -> Path:
    return app_documents_folder() / "captions"


class CaptionFileWriter:
    def __init__(self, folder: str | Path = "", clock=datetime.now):
        self.folder = Path(folder) if folder else default_captions_folder()
        self._clock = clock
        self._lock = threading.Lock()
        self.session_started = clock()

    @property
    def transcript_path(self) -> Path:
        return self.folder / f"transcript_{self.session_started:%Y-%m-%d_%H%M%S}.txt"

    def write_transcript(self, transcript: str) -> Path:
        """Replace this session's transcript file with the full transcript so far."""
        path = self.transcript_path
        header = (f"Interview transcript — started {self.session_started:%Y-%m-%d %H:%M:%S}, "
                  f"updated {self._clock():%Y-%m-%d %H:%M:%S}\n\n")
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\r\n") as fh:
                fh.write(header + transcript.strip() + "\n")
            tmp.replace(path)
        return path

    def path_for(self, when: datetime) -> Path:
        return self.folder / f"captions_{when:%Y-%m-%d}.txt"

    def append_note(self, note: str, target: str = "") -> Path:
        """Record a Ctrl+Enter that produced no question, so every press leaves a trace."""
        now = self._clock()
        path = self.path_for(now)
        sent_to = TARGET_LABELS.get(target, target)
        entry = f"[{now:%Y-%m-%d %H:%M:%S}]" + (f"  → {sent_to}" if sent_to else "") + f"\n({note})\n\n"
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\r\n") as fh:
                fh.write(entry)
        return path

    def append(self, question: CapturedQuestion, target: str = "") -> Path:
        """Append one entry and return the file path. Raises OSError on failure."""
        now = self._clock()
        path = self.path_for(now)
        sent_to = TARGET_LABELS.get(target, target)
        lines = [f"[{now:%Y-%m-%d %H:%M:%S}]" + (f"  → {sent_to}" if sent_to else ""), question.text.strip()]
        if question.full_text and question.full_text.strip() != question.text.strip():
            lines.append("(full caption) " + question.full_text.strip().replace("\n", "\n(full caption) "))
        if question.context:
            lines.append("(earlier) " + question.context.strip().replace("\n", "\n(earlier) "))
        entry = "\n".join(lines) + "\n\n"
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\r\n") as fh:
                fh.write(entry)
        log.info("Caption saved to %s (%d chars)", path.name, len(question.text))
        return path
