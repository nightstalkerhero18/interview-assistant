import sys
import threading
import time

import pytest
from PIL import Image, ImageDraw

from app.capture.accessibility_capture import CT_Button, CT_Group, CT_Image, CT_Text, AxNode, parse_caption_region
from app.capture.base import CaptionSource, CaptureResult
from app.capture.caption_buffer import CaptionBlock, CaptionBuffer
from app.capture.capture_worker import CaptureWorker
from app.capture.chrome_detector import looks_like_meet_title
from app.capture.ocr_capture import ImageChangeDetector, OcrCaptionSource, is_speaker_line, lines_to_blocks
from app.capture.screen_capture import region_to_rect
from app.capture.simulated_capture import SimulatedCaptionSource
from app.config.settings import OcrRegion, Settings
from app.utils.performance import PerfTracker


# ------------------------------------------------------------ chrome detection
@pytest.mark.parametrize("title,expected", [
    ("Meet - abc-defg-hij - Google Chrome", True),
    ("Meet – Weekly sync – Google Chrome", True),
    ("Google Meet - Google Chrome", True),
    ("abc-defg-hij - Google Chrome", True),
    ("Inbox - Gmail - Google Chrome", False),
    ("Meeting notes.docx - Google Docs - Google Chrome", False),
    ("", False),
])
def test_meet_title_detection(title, expected):
    assert looks_like_meet_title(title) is expected


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_list_chrome_windows_runs():
    from app.capture.chrome_detector import list_chrome_windows
    wins = list_chrome_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert w.exe == "chrome.exe"


# ------------------------------------------------------------ UIA parsing
def _text(t):
    return AxNode(CT_Text, t)


def _group(*children, name=""):
    return AxNode(CT_Group, name, children=list(children))


def test_parse_flattened_meet_tree():
    """Shape observed in real Chrome for a Meet-like caption DOM."""
    region = _group(
        _group(
            _group(_text("Jane Interviewer")),
            _group(_text("Can you explain how React memoization works?")),
            _group(_text("You")),
            _group(_text("Sure, so memoization caches results.")),
        ),
        AxNode(CT_Button, "Jump to bottom"),
        name="Captions",
    )
    blocks = parse_caption_region(region, ["Jump to bottom"])
    assert blocks == [
        CaptionBlock("Can you explain how React memoization works?", "Jane Interviewer"),
        CaptionBlock("Sure, so memoization caches results.", "You"),
    ]


def test_parse_nested_blocks_with_avatar_and_split_spans():
    region = _group(
        _group(AxNode(CT_Image, "Jane Interviewer"), _text("Jane Interviewer"),
               _group(_text("How do you"), _text("measure performance?"))),
        _group(AxNode(CT_Image, ""), _text("Raj"), _text("And in production?")),
        name="Captions",
    )
    blocks = parse_caption_region(region)
    assert blocks[0] == CaptionBlock("How do you measure performance?", "Jane Interviewer")
    assert blocks[1] == CaptionBlock("And in production?", "Raj")


def test_parse_without_speaker_names():
    region = _group(_group(_text("what is dependency injection?")), name="Captions")
    assert parse_caption_region(region) == [CaptionBlock("what is dependency injection?", None)]


def test_parse_ignores_ui_strings_and_empty():
    region = _group(_group(_text("arrow_downward")), AxNode(CT_Button, "Close"), name="Captions")
    assert parse_caption_region(region, ["arrow_downward"]) == []


# ------------------------------------------------------------ OCR text handling
def test_speaker_line_heuristic():
    assert is_speaker_line("Jane Interviewer")
    assert is_speaker_line("You")
    assert not is_speaker_line("Can you explain this?")
    assert not is_speaker_line("so the thing is that we")


def test_lines_to_blocks_with_speakers():
    lines = ["Jane Interviewer", "Can you explain how React", "memoization works?", "You", "Sure, so"]
    assert lines_to_blocks(lines) == [
        CaptionBlock("Can you explain how React memoization works?", "Jane Interviewer"),
        CaptionBlock("Sure, so", "You"),
    ]


def test_lines_to_blocks_ignore_and_no_heuristic():
    lines = ["Jane", "hello there", "arrow downward"]
    assert lines_to_blocks(lines, speaker_heuristic=False, ignore_strings=["arrow_downward"]) == [
        CaptionBlock("Jane hello there", None)]


def test_change_detector():
    det = ImageChangeDetector()
    img = Image.new("RGB", (400, 120), "black")
    assert det.changed(img)
    assert not det.changed(img.copy())
    img2 = img.copy()
    ImageDraw.Draw(img2).text((10, 40), "Hello world", fill="white")
    assert det.changed(img2)


def test_region_to_rect_scales_with_window():
    r = OcrRegion(0.1, 0.5, 0.5, 0.25)
    a = region_to_rect((0, 0, 1000, 800), r)
    b = region_to_rect((100, 100, 2100, 1700), r)  # moved + 2x size (e.g. DPI change)
    assert (a.left, a.top, a.width, a.height) == (100, 400, 500, 200)
    assert (b.left, b.top, b.width, b.height) == (200, 800, 1000, 400)


class _FakeEngine:
    def __init__(self, lang):
        self.calls = 0

    def recognize_lines(self, img):
        self.calls += 1
        return ["Jane", "What is CQRS?"]


def test_ocr_source_skips_unchanged_frames(monkeypatch):
    frames = [Image.new("RGB", (300, 80), "black")] * 3
    src = OcrCaptionSource(lambda: 1, lambda: OcrRegion(), engine_factory=_FakeEngine)
    it = iter(frames)
    monkeypatch.setattr(src._grabber, "grab", lambda hwnd, region: next(it))
    r1, r2, r3 = src.read(), src.read(), src.read()
    assert src._engine.calls == 1
    assert r1.ocr_ms is not None and r2.ocr_ms is None and r2.skipped_unchanged
    assert r3.blocks == [CaptionBlock("What is CQRS?", "Jane")]


# ------------------------------------------------------------ simulated source
def test_simulated_source_grows_and_buffer_merges(clock):
    src = SimulatedCaptionSource(words_per_second=4, pause_s=1, loop=False, clock=clock)
    buf = CaptionBuffer(finalize_after_s=0.8, clock=clock)
    src.open()
    for _ in range(140):
        buf.update(src.read().blocks)
        clock.advance(0.25)
        buf.tick()
    texts = [p.text for p in buf.paragraphs()]
    assert "Can you explain how React memoization works, and when you would avoid using it?" in " ".join(texts)
    # No paragraph should be a fragment of another one
    for i, a in enumerate(texts):
        for j, b in enumerate(texts):
            if i != j:
                assert not (a in b and len(a) < len(b)), (a, b)


# ------------------------------------------------------------ worker
class _ScriptedSource(CaptionSource):
    method_name = "Test source"

    def __init__(self):
        self.n = 0

    def read(self):
        self.n += 1
        if self.n == 3:
            raise RuntimeError("transient")
        text = "Tell me about yourself" if self.n < 6 else "Tell me about yourself and your last project"
        return CaptureResult(blocks=[CaptionBlock(text, "Jane")], source_ok=True, captions_visible=True,
                             capture_ms=1.0)


def test_worker_feeds_buffer_survives_errors_and_stops():
    statuses = []
    buf = CaptionBuffer()
    s = Settings(capture_interval_ms=50)
    w = CaptureWorker(s, buf, PerfTracker(), on_status=statuses.append,
                      source_factory=lambda m: _ScriptedSource(), simulate=True)
    w.start()
    deadline = time.time() + 3
    while time.time() < deadline and "last project" not in " ".join(p.text for p in buf.paragraphs()):
        time.sleep(0.05)
    w.set_paused(True)
    time.sleep(0.15)
    w.stop()
    w.join(2)
    assert not w.is_alive()
    assert [p.text for p in buf.paragraphs()] == ["Tell me about yourself and your last project"]
    assert [b.text for b in w.last_page_blocks] == ["Tell me about yourself and your last project"]
    states = [st.state for st in statuses]
    assert "receiving" in states and "error" in states and "paused" in states and states[-1] == "stopped"


def test_parse_real_meet_tree_2026_10():
    """Structure read from a real Google Meet call (Chrome, October 2026), class names kept."""
    def g(cls, *kids, name=""):
        return AxNode(CT_Group, name, cls, list(kids))
    region = g("vNKgIf UDinHf",
               g("nMcdL bj4p3b",
                 g("adE6rb", g("KcIKyf jxFHg", _text("Priya Sharma"))),
                 g("ygicle VbkSUe", _text(" "), _text("Thanks for joining."), _text(" "),
                   _text("Can you introduce yourself?"))),
               g("nMcdL bj4p3b",
                 g("adE6rb", g("KcIKyf jxFHg", _text("You"))),
                 g("ygicle VbkSUe", _text("Sure,"), _text("I'm a backend engineer."))),
               name="Captions")
    assert parse_caption_region(region, ["Captions"]) == [
        CaptionBlock("Thanks for joining. Can you introduce yourself?", "Priya Sharma"),
        CaptionBlock("Sure, I'm a backend engineer.", "You"),
    ]


def test_meet_caption_settings_panel_is_not_live_captions():
    """Real call: Meet's Settings > Captions tab is also named 'Captions'."""
    from app.capture.accessibility_capture import is_live_caption_tree
    combo = 50003
    settings_panel = _group(
        _group(_text("Font color"), AxNode(combo, "Default")),
        _group(_text("Background color"), AxNode(combo, "Default")),
        AxNode(CT_Button, "Reset"),
        _group(_text("Ahme")),
        name="Captions",
    )
    live = _group(_group(_group(_text("You")), _group(_text("Hi, hi, what's your name?"))),
                  AxNode(CT_Button, "Jump to bottom"), name="Captions")
    assert not is_live_caption_tree(settings_panel)
    assert is_live_caption_tree(live)


class _AxSource(CaptionSource):
    method_name = "Windows Accessibility"

    def __init__(self, page_exposed):
        self.page_exposed = page_exposed

    def read(self):
        return CaptureResult(source_ok=self.page_exposed, captions_visible=False,
                             message="captions off" if self.page_exposed else "page not exposed")


class _OcrSource(CaptionSource):
    method_name = "OCR Fallback"

    def read(self):
        return CaptureResult(blocks=[CaptionBlock("Font color Default", "Ahme")], source_ok=True,
                             captions_visible=True)


def _run_worker(page_exposed, calibrated, seconds=0.6):
    statuses = []
    s = Settings(capture_interval_ms=50, auto_fallback_after_s=0.2)
    s.ocr_region.calibrated = calibrated
    w = CaptureWorker(s, CaptionBuffer(), PerfTracker(), on_status=statuses.append,
                      source_factory=lambda m: _OcrSource() if m == "ocr" else _AxSource(page_exposed))
    w._ensure_window = lambda: True  # pretend a Meet window exists
    w._hwnd = 1
    w.start()
    time.sleep(seconds)
    method = w._method
    w.stop()
    w.join(2)
    return method, statuses


def test_no_ocr_fallback_when_page_readable_but_captions_hidden():
    """Real call: Meet settings open -> captions hidden -> OCR photographed the settings dialog."""
    method, _ = _run_worker(page_exposed=True, calibrated=True)
    assert method == "Windows Accessibility"


def test_no_ocr_fallback_with_uncalibrated_region():
    method, statuses = _run_worker(page_exposed=False, calibrated=False)
    assert method == "Windows Accessibility"
    assert any("not calibrated" in st.message for st in statuses)


def test_ocr_fallback_when_page_hidden_and_region_calibrated():
    method, _ = _run_worker(page_exposed=False, calibrated=True)
    assert method == "OCR Fallback"


def test_language_badge_in_caption_region_is_ignored():
    """Real call: a non-caption item in the region (the caption-language badge) became a question."""
    def g(cls, *kids, name=""):
        return AxNode(CT_Group, name, cls, list(kids))
    region = g("vNKgIf UDinHf",
               g("badge", _text("@"), _text("English"), _text("You")),
               g("nMcdL bj4p3b",
                 g("adE6rb", g("KcIKyf jxFHg", _text("You"))),
                 g("ygicle VbkSUe", _text("Did you learn it?"), _text("How old are you?"))),
               name="Captions")
    assert parse_caption_region(region, ["Captions"]) == [
        CaptionBlock("Did you learn it? How old are you?", "You")]


def test_ocr_language_names_are_normalized():
    from app.capture.ocr_capture import normalize_ocr_language
    assert normalize_ocr_language("English") == "en-US"
    assert normalize_ocr_language("en-US") == "en-US"
    assert normalize_ocr_language("") == "en-US"  # default
    assert normalize_ocr_language("Japanese") == normalize_ocr_language("日本語") == "ja-JP"  # others still work
