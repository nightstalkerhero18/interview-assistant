"""Real latency measurements (no hardcoded numbers)."""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass
class MetricSummary:
    last: float | None
    avg: float | None
    p95: float | None
    count: int

    def fmt(self, unit: str = "ms") -> str:
        if self.last is None:
            return "–"
        return f"{self.last:.0f}{unit} (avg {self.avg:.0f})"


class PerfTracker:
    """Rolling-window metrics, thread-safe."""

    CAPTURE = "capture_ms"
    OCR = "ocr_ms"
    SUBMIT = "submit_ms"           # hotkey press -> request sent
    FIRST_TOKEN = "first_token_ms"  # hotkey press -> first answer text
    TOTAL = "total_ms"              # hotkey press -> answer complete
    EXTRACT = "extract_ms"          # question extraction from the caption buffer
    FOCUS = "focus_ms"              # bring ChatGPT forward + focus its message box
    PASTE = "paste_ms"              # paste + verify (+ Enter with auto-submit)

    def __init__(self, window: int = 200):
        self._data: dict[str, deque[float]] = {}
        self._window = window
        self._lock = threading.Lock()

    def record(self, name: str, value_ms: float) -> None:
        with self._lock:
            self._data.setdefault(name, deque(maxlen=self._window)).append(float(value_ms))

    def summary(self, name: str) -> MetricSummary:
        with self._lock:
            values = list(self._data.get(name, ()))
        if not values:
            return MetricSummary(None, None, None, 0)
        ordered = sorted(values)
        p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
        return MetricSummary(values[-1], sum(values) / len(values), p95, len(values))

    def snapshot(self) -> dict[str, MetricSummary]:
        with self._lock:
            names = list(self._data)
        return {n: self.summary(n) for n in names}


class Stopwatch:
    def __init__(self) -> None:
        self.start = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self.start) * 1000.0
