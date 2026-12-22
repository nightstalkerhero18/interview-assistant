"""OCR fallback: read captions from a screen region with Windows.Media.Ocr.

Uses the OCR engine built into Windows 10/11 (no Tesseract install). OCR
only runs when the region image actually changed (cheap thumbnail diff).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable, Sequence

from PIL import Image, ImageChops, ImageOps

from app.capture.base import CaptionSource, CaptureResult, CaptureUnavailable
from app.capture.caption_buffer import CaptionBlock, normalize_text, split_inline_speaker
from app.capture.screen_capture import RegionGrabber
from app.config.settings import OcrRegion

log = logging.getLogger(__name__)

_NAME_WORD_RE = re.compile(r"^[A-Z][\w'\.-]*$")


class ImageChangeDetector:
    """Detects meaningful change between consecutive region images.

    Compares small grayscale thumbnails and counts pixels whose brightness
    changed noticeably; a single new word changes a few dozen pixels, while
    video compression noise changes almost none by more than ``pixel_delta``.
    """

    def __init__(self, pixel_delta: int = 28, min_changed_pixels: int = 3,
                 size: tuple[int, int] = (240, 72)):
        self.pixel_delta = pixel_delta
        self.min_changed = min_changed_pixels
        self.size = size
        self._prev: Image.Image | None = None

    def changed(self, img: Image.Image) -> bool:
        thumb = img.convert("L").resize(self.size, Image.BILINEAR)
        if self._prev is None or self._prev.size != thumb.size:
            self._prev = thumb
            return True
        diff = ImageChops.difference(thumb, self._prev)
        hist = diff.histogram()
        changed = sum(hist[self.pixel_delta:])
        if changed >= self.min_changed:
            self._prev = thumb
            return True
        return False

    def reset(self) -> None:
        self._prev = None


def is_speaker_line(line: str, known: Sequence[str] = ()) -> bool:
    t = line.strip()
    if not t:
        return False
    if t.casefold() in {k.casefold() for k in known}:
        return True
    if len(t) > 32 or t[-1] in ".?!,;:":
        return False
    words = t.split()
    if not 1 <= len(words) <= 3:
        return False
    return all(_NAME_WORD_RE.match(w) for w in words) or t.casefold() == "you"


def _ignore_key(text: str) -> str:
    return normalize_text(text.replace("_", " ")).casefold()


def lines_to_blocks(lines: Sequence[str], speaker_heuristic: bool = True,
                    known_speakers: Sequence[str] = (),
                    ignore_strings: Sequence[str] = ()) -> list[CaptionBlock]:
    """Group OCR lines into caption blocks. Speaker names are only taken from
    lines that look like names *and* are followed by caption text; otherwise
    the speaker stays unknown (never invented)."""
    blocks: list[CaptionBlock] = []
    speaker: str | None = None
    parts: list[str] = []
    ignore = {_ignore_key(x) for x in ignore_strings}
    clean = [normalize_text(x) for x in lines if normalize_text(x) and _ignore_key(x) not in ignore]
    for i, line in enumerate(clean):
        nxt = clean[i + 1] if i + 1 < len(clean) else None
        if speaker_heuristic and nxt and is_speaker_line(line, known_speakers) \
                and not is_speaker_line(nxt, known_speakers):
            if parts:
                blocks.append(CaptionBlock(" ".join(parts), speaker))
            speaker, parts = line, []
            continue
        parts.append(line)
    if parts:
        blocks.append(CaptionBlock(" ".join(parts), speaker))
    if speaker_heuristic:  # Zoom renders "Name: text" on one line
        blocks = [b if b.speaker else CaptionBlock(*reversed(split_inline_speaker(b.text))) for b in blocks]
    return blocks


class WindowsOcrEngine:
    """Thin synchronous wrapper around Windows.Media.Ocr (call from one thread)."""

    def __init__(self, language: str = "en-US"):
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.storage.streams import DataWriter
        except Exception as exc:
            raise CaptureUnavailable(
                "Windows OCR packages missing (pip install winrt-Windows.Media.Ocr ...)") from exc
        self._SoftwareBitmap = SoftwareBitmap
        self._fmt = BitmapPixelFormat.BGRA8
        self._alpha = BitmapAlphaMode.PREMULTIPLIED
        self._DataWriter = DataWriter
        engine = None
        language = normalize_ocr_language(language)
        if language:
            try:
                lang = Language(language)
                if OcrEngine.is_language_supported(lang):
                    engine = OcrEngine.try_create_from_language(lang)
            except Exception:
                engine = None
        if engine is None:
            engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise CaptureUnavailable("No Windows OCR language pack installed "
                                     "(Settings > Time & language > Language > add an OCR-capable language)")
        self._engine = engine
        self._loop = asyncio.new_event_loop()

    def recognize_lines(self, img: Image.Image) -> list[str]:
        # Upscale small text: Windows OCR is more accurate with ~20px+ glyphs.
        if img.height < 220:
            scale = 2
            img = img.resize((img.width * scale, img.height * scale), Image.BICUBIC)
        rgba = img.convert("RGBA")
        bgra = rgba.tobytes("raw", "BGRA")
        writer = self._DataWriter()
        writer.write_bytes(bgra)
        buffer = writer.detach_buffer()
        bitmap = self._SoftwareBitmap.create_copy_from_buffer(
            buffer, self._fmt, rgba.width, rgba.height)
        result = self._loop.run_until_complete(self._recognize(bitmap))
        return [line.text for line in result.lines]

    async def _recognize(self, bitmap):
        return await self._engine.recognize_async(bitmap)

    def close(self) -> None:
        try:
            self._loop.close()
        except Exception:
            pass


def preprocess_for_ocr(img: Image.Image) -> Image.Image:
    """Meet captions are light text on a dark box; invert to dark-on-light."""
    gray = img.convert("L")
    lo, hi = gray.getextrema()
    hist = gray.histogram()
    dark = sum(hist[:128]) > sum(hist[128:])
    if dark:
        gray = ImageOps.invert(gray)
    if hi - lo > 10:
        gray = ImageOps.autocontrast(gray)
    return gray.convert("RGB")


class OcrCaptionSource(CaptionSource):
    method_name = "OCR Fallback"

    def __init__(
        self,
        hwnd_provider: Callable[[], int],
        region_provider: Callable[[], OcrRegion],
        language: str = "en-US",
        capture_method: str = "window",
        speaker_heuristic: bool = True,
        ignore_strings: Sequence[str] = (),
        engine_factory: Callable[[str], object] | None = None,
    ):
        self._hwnd_provider = hwnd_provider
        self._region_provider = region_provider
        self._language = language
        self._grabber = RegionGrabber(capture_method)
        self._detector = ImageChangeDetector()
        self._speaker_heuristic = speaker_heuristic
        self._ignore = list(ignore_strings)
        self._engine_factory = engine_factory or WindowsOcrEngine
        self._engine = None
        self._last_blocks: list[CaptionBlock] = []
        self.known_speakers: list[str] = []

    def open(self) -> None:
        if self._engine is None:
            self._engine = self._engine_factory(self._language)

    def close(self) -> None:
        if self._engine is not None and hasattr(self._engine, "close"):
            self._engine.close()
        self._engine = None

    def reset(self) -> None:
        self._detector.reset()

    def read(self) -> CaptureResult:
        t0 = time.perf_counter()
        hwnd = self._hwnd_provider()
        if not hwnd:
            return CaptureResult(message="No Chrome/Meet window selected")
        if self._engine is None:
            self.open()
        img = self._grabber.grab(hwnd, self._region_provider())
        if img is None:
            return CaptureResult(message=self._grabber.last_error,
                                 capture_ms=(time.perf_counter() - t0) * 1000)
        if not self._detector.changed(img):
            return CaptureResult(blocks=list(self._last_blocks), source_ok=True,
                                 captions_visible=bool(self._last_blocks),
                                 message="OCR region unchanged", skipped_unchanged=True,
                                 capture_ms=(time.perf_counter() - t0) * 1000)
        t_ocr = time.perf_counter()
        lines = self._engine.recognize_lines(preprocess_for_ocr(img))
        ocr_ms = (time.perf_counter() - t_ocr) * 1000
        blocks = lines_to_blocks(lines, self._speaker_heuristic, self.known_speakers, self._ignore)
        self._last_blocks = blocks
        return CaptureResult(blocks=blocks, source_ok=True, captions_visible=bool(blocks),
                             message="Reading captions (OCR)" if blocks else "OCR: no text in caption region",
                             capture_ms=(time.perf_counter() - t0) * 1000, ocr_ms=ocr_ms)


def available_ocr_languages() -> list[str]:
    """Language tags Windows OCR can recognise on this PC (empty if Windows OCR is unavailable)."""
    try:
        from winrt.windows.media.ocr import OcrEngine
        return [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
    except Exception:
        return []


LANGUAGE_NAMES = {"english": "en-US", "japanese": "ja-JP", "日本語": "ja-JP", "chinese": "zh-CN",
                  "korean": "ko-KR", "vietnamese": "vi-VN"}


def normalize_ocr_language(value: str) -> str:
    """'English' / 'en-US' (or another language name) -> a BCP-47 tag Windows OCR understands."""
    v = (value or "").strip()
    return LANGUAGE_NAMES.get(v.casefold(), v) or "en-US"


def ocr_language_status(wanted: str = "en-US") -> str:
    wanted = normalize_ocr_language(wanted)
    langs = available_ocr_languages()
    if not langs:
        return "Windows OCR not available"
    base = wanted.split("-")[0].lower()
    if any(t.lower().split("-")[0] == base for t in langs):
        return f"{wanted} OCR installed ({', '.join(langs)})"
    return (f"{wanted} OCR NOT installed (have: {', '.join(langs)}). Add the language with OCR in "
            "Windows Settings → Time & language → Language. Only needed for the OCR fallback.")
