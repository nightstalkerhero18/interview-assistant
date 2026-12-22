"""Simulated caption source for test mode (no Chrome, no Meet needed).

Replays a scripted interview the way Meet renders captions: blocks grow word
by word, earlier blocks stay visible for a while, speakers alternate.
"""
from __future__ import annotations

import time

from app.capture.base import CaptionSource, CaptureResult
from app.capture.caption_buffer import CaptionBlock

DEFAULT_SCRIPT: list[tuple[str, str]] = [
    ("Priya Sharma", "Thanks for joining today. Let's start with React."),
    ("Priya Sharma", "Can you explain how React memoization works, and when you would avoid using it?"),
    ("You", "Sure. Memoization in React means caching results so we skip work when inputs have not changed."),
    ("Priya Sharma", "Okay, makes sense."),
    ("Priya Sharma", "How would you design an idempotent payment webhook handler on AWS Lambda?"),
    ("You", "I would start with the event id as an idempotency key."),
    ("Priya Sharma", "Last one. How do you find the cause of a memory leak in a Node.js service in production?"),
]


class SimulatedCaptionSource(CaptionSource):
    method_name = "Simulated captions"

    def __init__(self, script: list[tuple[str, str]] | None = None, words_per_second: float = 3.0,
                 pause_s: float = 2.0, visible_blocks: int = 2, loop: bool = True,
                 clock=time.monotonic):
        self._script = script or DEFAULT_SCRIPT
        self._wps = words_per_second
        self._pause = pause_s
        self._visible = visible_blocks
        self._loop = loop
        self._clock = clock
        self._t0 = None
        # precompute timeline: (start, end, speaker, words)
        self._timeline = []
        t = 0.0
        for speaker, text in self._script:
            words = text.split()
            dur = len(words) / self._wps
            self._timeline.append((t, t + dur, speaker, words))
            t += dur + self._pause
        self._cycle = t

    def open(self) -> None:
        self._t0 = self._clock()

    def read(self) -> CaptureResult:
        if self._t0 is None:
            self.open()
        elapsed = self._clock() - self._t0
        if self._loop and self._cycle:
            elapsed %= self._cycle
        shown: list[CaptionBlock] = []
        for start, end, speaker, words in self._timeline:
            if elapsed < start:
                break
            n = len(words) if elapsed >= end else max(1, int((elapsed - start) * self._wps))
            block = CaptionBlock(" ".join(words[:n]), speaker)
            # Meet keeps one block per continuous speaker turn
            if shown and shown[-1].speaker == speaker:
                shown[-1] = CaptionBlock(shown[-1].text + " " + block.text, speaker)
            else:
                shown.append(block)
        shown = shown[-self._visible:]
        return CaptureResult(blocks=shown, source_ok=True, captions_visible=True,
                             message="Simulated captions", capture_ms=0.05)
