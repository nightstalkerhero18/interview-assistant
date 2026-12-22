"""Prevents accidental repeated sends.

* A press within ``min_interval_s`` of the previous send is ignored.
* A question that is (nearly) the same as the previous send is skipped.
  Pressing Ctrl+Enter again within ``override_window_s`` sends it anyway,
  for when the interviewer really did repeat the question.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from difflib import SequenceMatcher

_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def question_key(text: str) -> str:
    """Comparison key: case, spaces and punctuation ignored (works for Japanese too)."""
    return _STRIP_RE.sub("", text.casefold())


def similarity(a: str, b: str) -> float:
    ka, kb = question_key(a), question_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    return SequenceMatcher(None, ka, kb, autojunk=False).ratio()


@dataclass
class Decision:
    send: bool
    reason: str = ""


class DuplicateDetector:
    def __init__(self, min_interval_s: float = 2.0, threshold: float = 0.9, override_window_s: float = 8.0,
                 clock=time.monotonic):
        self.min_interval_s = min_interval_s
        self.threshold = threshold
        self.override_window_s = override_window_s
        self._clock = clock
        self._last_text = ""
        self._last_sent_at: float | None = None
        self._skipped_text = ""
        self._skipped_at: float | None = None

    def check(self, text: str, threshold: float | None = None) -> Decision:
        threshold = self.threshold if threshold is None else threshold
        now = self._clock()
        if self._last_sent_at is not None and now - self._last_sent_at < self.min_interval_s:
            return Decision(False, f"Ignored: less than {self.min_interval_s:g} s since the last send.")
        if self._last_text and similarity(text, self._last_text) >= threshold:
            repeat_press = (self._skipped_at is not None and now - self._skipped_at <= self.override_window_s
                            and similarity(text, self._skipped_text) >= threshold)
            if not repeat_press:
                self._skipped_text, self._skipped_at = text, now
                return Decision(False, "Nothing new since the last send — skipped. "
                                       "Press Ctrl+Enter again to send it anyway.")
        return Decision(True)

    def record_sent(self, text: str) -> None:
        self._last_text = text
        self._last_sent_at = self._clock()
        self._skipped_text, self._skipped_at = "", None

    def reset(self) -> None:
        self.__init__(self.min_interval_s, self.threshold, self.override_window_s, self._clock)
