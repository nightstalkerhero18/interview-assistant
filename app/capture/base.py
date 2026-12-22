"""Shared types for caption capture sources."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.capture.caption_buffer import CaptionBlock


class CaptureUnavailable(Exception):
    """The capture method cannot work right now (with a user-facing reason)."""


@dataclass
class CaptureResult:
    blocks: list[CaptionBlock] = field(default_factory=list)
    source_ok: bool = False        # the source could look at the caption area at all
    captions_visible: bool = False  # a caption container/region was found
    message: str = ""              # user-facing status detail
    capture_ms: float = 0.0
    ocr_ms: float | None = None    # only when OCR actually ran
    skipped_unchanged: bool = False
    # (speaker, text) per on-screen caption line, when the source knows the line breaks
    screen_lines: list | None = None


class CaptionSource:
    """Interface implemented by accessibility, OCR and simulated sources.

    All methods are called from the capture worker thread only.
    """
    method_name = "Unknown"

    def open(self) -> None:  # pragma: no cover - interface
        pass

    def read(self) -> CaptureResult:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - interface
        pass
