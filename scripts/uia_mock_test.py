"""Developer check: verify the UIA caption reader against a local Meet-like page.

This launches a *separate, temporary, throw-away* Chrome instance (its own
--user-data-dir in %TEMP%) showing tests/fixtures/meet_caption_mock.html, so
your real Chrome profile is never touched. The application itself never
launches Chrome; this script exists only to test the accessibility parser.

    python scripts/uia_mock_test.py               # with --force-renderer-accessibility
    python scripts/uia_mock_test.py --no-flag     # shows the "not exposed" diagnosis
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.capture.accessibility_capture import AccessibilityCaptionSource  # noqa: E402
from app.capture.caption_buffer import CaptionBuffer  # noqa: E402
from app.capture.chrome_detector import list_chrome_windows  # noqa: E402

CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-flag", action="store_true")
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--ocr", action="store_true", help="test the OCR fallback instead of UIA")
    ap.add_argument("--page", choices=["meet", "zoom"], default="meet")
    args = ap.parse_args()
    chrome = next((p for p in CHROME_CANDIDATES if p.exists()), None)
    if not chrome:
        print("chrome.exe not found")
        return 2
    page = (ROOT / "tests" / "fixtures" / f"{args.page}_caption_mock.html").as_uri()
    marker = "abc-defg-hij" if args.page == "meet" else "Zoom Meeting"
    profile = Path(tempfile.mkdtemp(prefix="meet_uia_test_"))
    # Occlusion flags keep the throw-away window rendering while it sits behind your other windows.
    cmd = [str(chrome), f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
           "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
           "--new-window", page]
    if not args.no_flag:
        cmd.insert(1, "--force-renderer-accessibility")
    proc = subprocess.Popen(cmd)
    try:
        hwnd = 0
        for _ in range(40):
            time.sleep(0.25)
            wins = [w for w in list_chrome_windows() if marker in w.title]
            if wins:
                hwnd = wins[0].hwnd
                print("Found mock window:", wins[0].title, "platform:", wins[0].platform)
                break
        if not hwnd:
            print("FAIL: mock window not found")
            return 1
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            if args.ocr:
                from app.capture.ocr_capture import OcrCaptionSource
                from app.config.settings import OcrRegion
                src = OcrCaptionSource(lambda: hwnd, lambda: OcrRegion(0.05, 0.62, 0.75, 0.36),
                                       ignore_strings=["arrow_downward", "Jump to bottom"])
            else:
                src = AccessibilityCaptionSource(lambda: hwnd, ["Captions"], ["arrow_downward", "Jump to bottom"],
                                                 refind_interval_s=0.5)
            src.open()
            buf = CaptionBuffer(finalize_after_s=1.0)
            t_end = time.time() + args.seconds
            timings, ocr_t, last_msg = [], [], ""
            while time.time() < t_end:
                res = src.read()
                if res.message != last_msg:
                    print("status:", res.message)
                    last_msg = res.message
                if res.captions_visible:
                    timings.append(res.capture_ms)
                if res.ocr_ms is not None:
                    ocr_t.append(res.ocr_ms)
                buf.update(res.blocks)
                time.sleep(0.25)
            if not args.ocr:
                print("web content exposed:", src.web_content_exposed, "| region find ms:", src.last_find_ms)
            if ocr_t:
                ocr_t.sort()
                print(f"OCR ms: median {ocr_t[len(ocr_t)//2]:.0f}, max {ocr_t[-1]:.0f}, runs={len(ocr_t)}")
            if timings:
                timings.sort()
                print(f"capture ms: median {timings[len(timings)//2]:.1f}, max {timings[-1]:.1f}, n={len(timings)}")
            for p in buf.paragraphs():
                print(f"  [{p.id}] {p.speaker!r}: {p.text}  (final={p.finalized}, revisions={p.revisions})")
            q = buf.build_question(2, ["You"])
            print("Question:", q.text if q else None)
            return 0 if (args.no_flag or buf.paragraphs()) else 1
    finally:
        proc.terminate()
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        time.sleep(1.0)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
