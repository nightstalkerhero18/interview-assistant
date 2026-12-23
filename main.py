"""Google Meet AI Interview Assistant — entry point.

    python main.py                    normal mode (existing Chrome + Meet)
    python main.py --test-mode        simulated captions + offline fake answers
    python main.py --simulate         simulated captions, real OpenAI answers
    python main.py --list-windows     print detected Chrome windows and exit
    python main.py --dump-uia [HWND]  write the Chrome window's accessibility tree to a file
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for candidate in (_base_dir() / ".env", Path.cwd() / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            break


def _cli_list_windows() -> int:
    from app.capture.chrome_detector import list_chrome_windows
    wins = list_chrome_windows()
    if not wins:
        print("No visible Chrome windows found.")
        return 1
    for w in wins:
        print(w.label, "(minimized)" if w.minimized else "")
    return 0


def _cli_dump_uia(hwnd_arg: str | None) -> int:
    from app.capture.accessibility_capture import AccessibilityCaptionSource, dump_tree
    from app.capture.chrome_detector import pick_window
    from app.controller import diagnostics_dir
    import uiautomation as auto
    hwnd = int(hwnd_arg) if hwnd_arg else 0
    w = pick_window(hwnd)
    if not w:
        print("No Meet/Chrome window found. Pass a window handle from --list-windows.")
        return 1
    out = diagnostics_dir() / f"uia_tree_{w.hwnd}.txt"
    with auto.UIAutomationInitializerInThread():
        src = AccessibilityCaptionSource(lambda: w.hwnd, refind_interval_s=0)
        src.open()
        exposed = src.check_web_content(w.hwnd)
        res = src.read()
        n = dump_tree(w.hwnd, out)
    print(f"Window: {w.title}")
    print(f"Web content exposed to UI Automation: {exposed}")
    print(f"Caption region found: {res.captions_visible}  blocks: {len(res.blocks)}")
    print(f"Status: {res.message}")
    print(f"Wrote {n} nodes to {out}")
    print("NOTE: this file can contain on-screen text (including captions). Delete it when done.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Google Meet AI Interview Assistant")
    ap.add_argument("--test-mode", action="store_true", help="simulated captions and offline answers")
    ap.add_argument("--simulate", action="store_true", help="simulated captions (no Chrome needed)")
    ap.add_argument("--fake-ai", action="store_true", help="offline fake answers (no API key needed)")
    ap.add_argument("--list-windows", action="store_true")
    ap.add_argument("--dump-uia", nargs="?", const="", metavar="HWND")
    ap.add_argument("--console-log", action="store_true", help="also log to the console")
    ap.add_argument("--self-test", metavar="PNG", help="test mode: auto-press the capture action, save a "
                                                       "screenshot of the window to PNG and exit")
    args = ap.parse_args(argv)

    os.chdir(_base_dir())
    sys.path.insert(0, str(_base_dir()))
    _load_env()

    from app.config.settings import SettingsStore, app_home
    from app.utils.logging_config import setup_logging

    store = SettingsStore()
    settings = store.load()
    from app.utils.caption_log import app_documents_folder
    # Logs live in Documents (no caption text or keys in them) so they are easy to find and share.
    log_file = setup_logging(app_documents_folder() / "logs", settings.log_level,
                             console=args.console_log or not getattr(sys, "frozen", False))
    log = logging.getLogger("main")

    if args.list_windows:
        return _cli_list_windows()
    if args.dump_uia is not None:
        return _cli_dump_uia(args.dump_uia or None)

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MeetAIAssistant")
        except Exception:
            pass

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.controller import AppController

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Meet AI Assistant")
    app.setQuitOnLastWindowClosed(False)  # tray icon keeps the app alive when the window is hidden
    icon_path = Path(getattr(sys, "_MEIPASS", _base_dir())) / "assets" / "icon.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    simulate = args.simulate or args.test_mode or bool(args.self_test)
    fake_ai = args.fake_ai or args.test_mode or bool(args.self_test)
    log.info("Starting (simulate=%s, fake_ai=%s, log=%s)", simulate, fake_ai, log_file)
    if not (args.self_test or os.environ.get("MEET_ASSISTANT_HOME")):
        from app.utils.single_instance import take_over
        app._single_instance = take_over(app, app.quit)
    controller = AppController(app, store, simulate=simulate, fake_ai=fake_ai)
    app.aboutToQuit.connect(_exit_even_if_stuck)
    app.aboutToQuit.connect(controller.shutdown)
    controller.start()
    if args.self_test:
        _schedule_self_test(app, controller, Path(args.self_test))
    return app.exec()


def _exit_even_if_stuck(after_s: float = 12.0) -> None:
    """Never stay in the background after quitting, e.g. if another program blocks a thread's cleanup."""
    import threading

    def force():
        logging.getLogger("main").warning("Shutdown took over %.0f s; ending the process", after_s)
        os._exit(0)

    timer = threading.Timer(after_s, force)
    timer.daemon = True
    timer.start()


def _schedule_self_test(app, controller, out: Path) -> None:
    """Drive the real GUI pipeline without synthesizing key presses on the desktop."""
    from PySide6.QtCore import QTimer

    from app.utils.transcript_export import InterviewTranscript
    controller.transcript = InterviewTranscript(out.parent / "selftest_transcripts")  # never the user's folder

    def ask():
        print("Buffer paragraphs:", len(controller.buffer.paragraphs()))
        controller.ask()

    def finish():
        controller.window.grab().save(str(out))
        controller.dashboard.grab().save(str(out.with_name(out.stem + "_dashboard.png")))
        controller.end_interview()
        if controller._transcript_dialog is not None:
            controller._transcript_dialog.grab().save(str(out.with_name(out.stem + "_transcript.png")))
            print("Transcript:", controller.transcript.path)
        q = controller.window.question_label.text()
        print("Question shown:", q)
        print("Answer chars:", len(controller.window.answer_text()))
        print("Metrics:", controller.window.metrics_label.text())
        print("Status:", controller.window.status_label.text())
        print("Screenshot:", out)
        app.quit()

    QTimer.singleShot(9000, ask)
    QTimer.singleShot(16000, finish)


if __name__ == "__main__":
    sys.exit(main())
