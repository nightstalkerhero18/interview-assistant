"""Wires capture, hotkeys, OpenAI and the GUI together (runs on the Qt thread).

Worker threads never touch widgets: they emit Qt signals, which Qt delivers
to this object on the GUI thread (queued connections).
"""
from __future__ import annotations

import logging
import re
import threading
import time

from PySide6.QtCore import QMimeData, QObject, QPoint, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from app.ai.context_manager import ContextManager
from app.ai.openai_client import (AnswerCallbacks, AnswerEngine, AnswerRequest, FakeBackend,
                                  OpenAIBackend)
from app.ai.prompt_builder import (MAX_OUTPUT_TOKENS, PromptCache, build_chatgpt_primer, build_chatgpt_question,
                                   build_user_prompt)
from app.capture.caption_buffer import CaptionBuffer, CapturedQuestion
from app.capture.capture_worker import CaptureStatus, CaptureWorker
from app.capture.chrome_detector import (CHROME_BUSY_TEXT, ChromeNotResponding, chrome_unresponsive,
                                         list_chrome_windows)
from app.chatgpt.bridge import ChatGPTBridge, SendResult, find_chatgpt_windows, has_chat_id, is_new_chat
from app.config.settings import Settings, SettingsStore, app_home
from app.gui.floating_window import FloatingWindow
from app.gui.main_window import DashboardWindow
from app.processing.duplicate_detector import DuplicateDetector
from app.hotkeys.global_hotkeys import GlobalHotkeyManager, RegistrationResult
from app.utils.caption_log import CaptionFileWriter
from app.utils.transcript_export import InterviewTranscript
from app.utils.logging_config import set_level
from app.utils.performance import PerfTracker

log = logging.getLogger(__name__)

STATUS_TEXT = {
    "searching": "Connecting",
    "monitoring": "Monitoring",
    "receiving": "Capturing",
    "paused": "Paused",
    "error": "Error",
    "stopped": "Stopped",
}


def snapshot_clipboard(clipboard) -> QMimeData:
    """Copy of the clipboard's text, HTML and image, to put back after pasting into ChatGPT.

    Copying every raw clipboard format crashed (access violation) with some formats other
    programs put on the clipboard, so only the common, safely readable kinds are kept.
    """
    saved = QMimeData()
    try:
        current = clipboard.mimeData()
        if current is None:
            return saved
        if current.hasText():
            saved.setText(current.text())
        if current.hasHtml():
            saved.setHtml(current.html())
        if current.hasImage():
            saved.setImageData(current.imageData())
        if current.hasUrls():
            saved.setUrls(current.urls())
    except Exception:
        log.debug("Clipboard snapshot failed", exc_info=True)
    return saved


class _Bridge(QObject):
    """Signals emitted from worker threads."""
    capture_status = Signal(object)
    buffer_changed = Signal()
    hotkey = Signal(str)
    hotkey_results = Signal(object)
    ai_started = Signal(int)
    ai_submitted = Signal(int, float)
    ai_first = Signal(int, float)
    ai_delta = Signal(int, str)
    ai_done = Signal(int, float, str)
    ai_error = Signal(int, str)
    check_result = Signal(bool, str)
    chatgpt_result = Signal(object)  # SendResult
    chat_got_id = Signal(int, str, str)  # ChatGPT window, its conversation, its title
    chatgpt_windows = Signal(object, bool)  # windows found, Chrome not responding


class AppController(QObject):
    ASK_DEBOUNCE_S = 0.35
    NEW_CHAT_FOLLOW_S = 60.0   # after a paste into a new chat: how long its new address is accepted
    NEW_CHAT_POLL_S = 0.5

    def __init__(self, app: QApplication, store: SettingsStore, simulate: bool = False, fake_ai: bool = False):
        super().__init__()
        self.app = app
        self.store = store
        self.settings: Settings = store.load()
        self.simulate = simulate
        self.fake_ai = fake_ai
        # Test mode answers in the floating window only; it never pastes into the real ChatGPT.
        self.target_override = "api" if fake_ai else None
        self.perf = PerfTracker()
        self.buffer = CaptionBuffer(max_paragraphs=self.settings.caption_buffer_paragraphs,
                                    finalize_after_s=self.settings.paragraph_finalize_s)
        self.context = ContextManager()
        self.prompts = PromptCache()
        self.bridge = _Bridge()
        self._last_question: CapturedQuestion | None = None
        self._last_ask = 0.0
        self._pressed_at: float | None = None   # when Ctrl+Enter was pressed, for the timing log
        self._caption_wait_ms = 0.0
        self._generating_id = 0
        self._capture_status: CaptureStatus | None = None
        self._settings_dialog = None
        self.chatgpt = ChatGPTBridge()
        self.caption_file = CaptionFileWriter(self.settings.captions_folder)
        self._chatgpt_busy = False
        self._finding_windows = False
        self._quitting = False
        self._clipboard_restore = (None, None)
        self._busy = False                      # one Ctrl+Enter at a time (wait, extract, send)
        self._last_destination: str | None = None  # conversation the last question was written for
        self._pending_question: CapturedQuestion | None = None  # its bookmark moves once the paste succeeds
        self._pending_sent_text = ""            # question text to record as sent once the paste succeeds
        self._bound: tuple[int, str] | None = None  # (ChatGPT hwnd, conversation) confirmed this session
        self._new_chat_until = 0.0              # see _follow_new_chat
        self._following = False
        self.dupes = DuplicateDetector(self.settings.min_send_interval_s, self.settings.duplicate_similarity)
        self.transcript = InterviewTranscript()
        self._transcript_saved_version = -1
        self._transcript_dialog = None

        self.dashboard = DashboardWindow()
        self._connect_dashboard()
        self.window = FloatingWindow(self.settings.theme, self.settings.font_size, self.settings.opacity,
                                     self.settings.no_activate)
        self.window.set_answer_mode(self.settings.answer_mode)
        self._restore_geometry()
        self._connect_window()
        self._connect_bridge()

        self.engine = AnswerEngine(self._make_backend, AnswerCallbacks(
            on_started=self.bridge.ai_started.emit,
            on_delta=self.bridge.ai_delta.emit,
            on_first_token=self.bridge.ai_first.emit,
            on_done=self.bridge.ai_done.emit,
            on_error=self.bridge.ai_error.emit,
            on_submitted=self.bridge.ai_submitted.emit,
        ))
        self.worker = self._new_worker()
        self.hotkeys = GlobalHotkeyManager(on_result=self.bridge.hotkey_results.emit)
        self.hotkeys.set_bindings(self._hotkey_bindings())
        self._tray = self._make_tray()

        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(1000)
        self._metrics_timer.timeout.connect(self._update_metrics)
        # Whole-interview transcript is autosaved, so a crash or a forgotten "End interview" loses nothing.
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(60_000)
        self._autosave_timer.timeout.connect(self._autosave_transcript)

    # ------------------------------------------------------------- lifecycle
    def _answer_window_used(self) -> bool:
        """The floating answer window shows OpenAI API answers; with ChatGPT the dashboard is the only window."""
        return (self.target_override or self.settings.answer_target) in ("api", "both")

    def start(self) -> None:
        if self._answer_window_used():
            self.window.show()
        self.dashboard.set_answer_window_available(self._answer_window_used())
        self.dashboard.show()
        self.worker.start()
        self.hotkeys.start()
        self._metrics_timer.start()
        self._autosave_timer.start()
        self.refresh_chatgpt_windows()
        self._show_ocr_status()
        uses_api = (self.target_override or self.settings.answer_target) in ("api", "both")
        if not uses_api:
            self.window.set_answer("_Answers appear in your ChatGPT window. Press Ctrl+Enter after the "
                                   "interviewer's question._")
        elif not self.fake_ai and not SettingsStore.get_api_key():
            self.window.set_answer("**OpenAI API key not set**\n\nOpen **Settings → OpenAI** and add your key "
                                   "(stored in Windows Credential Manager), or set `OPENAI_API_KEY` in `.env`.")
        elif not self.fake_ai:
            # Validate model + warm up the HTTPS connection in the background.
            self.engine.check(self.settings.model, self.bridge.check_result.emit)
        if self.settings.chatgpt_keep_on_top:
            self.chatgpt.set_topmost(self.settings.chatgpt_hwnd, True)

    def quit(self) -> None:
        """Exit the app completely: every window, the tray icon and the background threads."""
        if self._quitting:
            return
        self._quitting = True
        # Not directly: this can be called from a window's closeEvent, and quitting closes windows.
        QTimer.singleShot(0, self.app.quit)

    def shutdown(self) -> None:
        log.info("Shutting down")
        self._quitting = True
        self._autosave_transcript()
        self._save_geometry()
        # Everything visible goes first; stopping the threads below can take a few seconds.
        if self._tray:
            self._tray.hide()
        for w in (self._transcript_dialog, self.window, self.dashboard):
            if w is not None:
                w.close()
        self._metrics_timer.stop()
        self.hotkeys.stop()
        self.worker.stop()
        self.worker.join(3.0)
        self.engine.shutdown()
        if self.settings.chatgpt_keep_on_top:
            try:
                self.chatgpt.set_topmost(self.settings.chatgpt_hwnd, False)
            except Exception:
                pass

    def _new_worker(self) -> CaptureWorker:
        return CaptureWorker(self.settings, self.buffer, self.perf,
                             on_status=self.bridge.capture_status.emit,
                             on_buffer_changed=self.bridge.buffer_changed.emit,
                             simulate=self.simulate)

    def _make_backend(self):
        if self.fake_ai:
            return FakeBackend()
        return OpenAIBackend(SettingsStore.get_api_key(), self.settings.base_url, self.settings.request_timeout_s)

    # ------------------------------------------------------------- wiring
    def _connect_window(self) -> None:
        w = self.window
        w.regenerate_clicked.connect(self.regenerate)
        w.copy_clicked.connect(self.copy_answer)
        w.pause_clicked.connect(self.toggle_pause)
        w.settings_clicked.connect(self.open_settings)
        w.hide_clicked.connect(self.window.hide)
        w.quit_clicked.connect(self.quit)
        w.answer_mode_changed.connect(self._set_answer_mode)
        w.chatgpt_clicked.connect(self.send_question_to_chatgpt)

    def _connect_bridge(self) -> None:
        b = self.bridge
        b.capture_status.connect(self._on_capture_status)
        b.hotkey.connect(self._on_hotkey)
        b.hotkey_results.connect(self._on_hotkey_results)
        b.ai_started.connect(self._on_ai_started)
        b.ai_submitted.connect(lambda rid, ms: self.perf.record(PerfTracker.SUBMIT, ms))
        b.ai_first.connect(self._on_ai_first)
        b.ai_delta.connect(self._on_ai_delta)
        b.ai_done.connect(self._on_ai_done)
        b.ai_error.connect(self._on_ai_error)
        b.check_result.connect(self._on_check_result)
        b.chatgpt_result.connect(self._on_chatgpt_result)
        b.chat_got_id.connect(self._on_chat_got_id)
        b.chatgpt_windows.connect(self._on_chatgpt_windows)

    def _hotkey_bindings(self) -> dict:
        hk = self.settings.hotkeys
        emit = self.bridge.hotkey.emit
        return {
            "ask": (hk.ask, lambda: emit("ask")),
            "regenerate": (hk.regenerate, lambda: emit("regenerate")),
            "copy": (hk.copy, lambda: emit("copy")),
            "toggle_window": (hk.toggle_window, lambda: emit("toggle_window")),
            "pause": (hk.pause, lambda: emit("pause")),
            "send_chatgpt": (hk.send_chatgpt, lambda: emit("send_chatgpt")),
        }

    def _make_tray(self) -> QSystemTrayIcon | None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon = self.app.windowIcon()
        if icon.isNull():
            icon = self.app.style().standardIcon(self.app.style().StandardPixmap.SP_MessageBoxInformation)
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip("Meet AI Assistant")
        menu = QMenu()
        for text, slot in (("Show dashboard", self.show_dashboard), ("Settings…", self.open_settings),
                           ("Pause / resume monitoring", self.toggle_pause),
                           ("Send interview setup to ChatGPT", self.prime_chatgpt),
                           ("End interview — save whole transcript", self.end_interview), ("Quit", self.quit)):
            act = QAction(text, menu)
            act.triggered.connect(slot)
            menu.addAction(act)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self.show_dashboard()
                               if reason == QSystemTrayIcon.Trigger else None)
        tray.show()
        self._tray_menu = menu
        return tray

    # ------------------------------------------------------------- actions
    @Slot(str)
    def _on_hotkey(self, action: str) -> None:
        {"ask": self.ask, "regenerate": self.regenerate, "copy": self.copy_answer,
         "toggle_window": self.toggle_window, "pause": self.toggle_pause,
         "send_chatgpt": self.send_question_to_chatgpt}.get(action, lambda: None)()

    def ask(self, pressed_at: float | None = None, target: str | None = None) -> None:
        pressed_at = pressed_at or time.perf_counter()
        log.info("Capture requested (hotkey/button)")
        now = time.monotonic()
        if now - self._last_ask < self.ASK_DEBOUNCE_S:
            return  # key bounce / accidental double press
        self._last_ask = now
        if self._busy:
            self._status("Still handling the previous Ctrl+Enter — wait a moment.", error=False)
            return
        self._busy = True
        target = target or self.target_override or self.settings.answer_target
        self._after_captions_settle(lambda: self._ask_now(pressed_at, target))

    def _status(self, text: str, error: bool = False) -> None:
        self.window.set_status("error" if error else "monitoring", text)
        self.dashboard.set_send_status(text)
        self.dashboard.set_error(text if error else "")

    MAX_CAPTION_WAIT_S = 4.0

    def _after_captions_settle(self, then) -> None:
        """Run ``then`` once Meet has shown the last spoken words.

        Meet shows words 0.5-2 s after they are spoken. In real calls a press
        right after speaking was captured 2 ms later, before Meet had shown ANY
        of the last sentence, so "captions are quiet" is not enough. Always waits
        ``caption_min_wait_ms``, then until the text has been unchanged for
        ``caption_settle_ms``, at most MAX_CAPTION_WAIT_S in total. Windows Live
        Captions has its own, shorter waits (``live_caption_...``).
        """
        s = self.settings
        if s.capture_mode == "livecaptions":
            waits = s.live_caption_min_wait_ms, s.live_caption_settle_ms, s.live_caption_max_wait_ms
        else:
            waits = s.caption_min_wait_ms, s.caption_settle_ms, self.MAX_CAPTION_WAIT_S * 1000
        min_wait, settle, max_wait = (ms / 1000.0 for ms in waits)
        clock = time.monotonic
        started = clock()

        def done(now: float) -> bool:
            if now - started >= max_wait:
                return True
            return now - started >= min_wait and now - self.buffer.last_content_change >= settle

        if done(started):
            then()
            return
        self.window.set_status("generating", "Waiting for the last caption words…")
        self.dashboard.set_send_status("Waiting for the last caption words…")
        timer = QTimer(self)
        timer.setInterval(50)

        def tick():
            if done(clock()):
                timer.stop()
                timer.deleteLater()
                then()

        timer.timeout.connect(tick)
        timer.start()

    def _watch_for_late_words(self) -> None:
        """Tell the user if caption text still changes shortly after a send."""
        sent_at = time.monotonic()

        def check():
            if self.buffer.last_content_change > sent_at:
                self.window.set_status("monitoring", "New caption words arrived after sending — press "
                                                     "Ctrl+Enter again to include them.")
        QTimer.singleShot(3000, check)

    def _ask_now(self, pressed_at: float, target: str) -> None:
        self._pressed_at = pressed_at
        self._caption_wait_ms = (time.perf_counter() - pressed_at) * 1000
        try:
            if not self._destination_known(target):
                return
            q = self._capture_question(target)
            if q is None:
                return
            # A caption window always overlaps the previous one, so only an unchanged window is a repeat.
            exact = self.settings.send_mode in ("screen_lines", "last_sentences", "page_captions", "recent_captions")
            # New captions are never a repeat, even if the same words were said again (threshold > 1).
            decision = self.dupes.check(q.text, threshold=1.1 if q.since_last is not None else
                                        1.0 if exact else None)
            if not decision.send:
                self._status(decision.reason)
                self._note(f"Not sent: {decision.reason}", target)
                return
            if self.settings.review_before_send:
                from app.gui.review_dialog import ReviewDialog
                dest = "ChatGPT" if target == "chatgpt" else "AI answer window" if target == "api" else "both"
                dlg = ReviewDialog(q.text, dest)
                if not dlg.exec() or not dlg.question():
                    self._status("Not sent (cancelled in preview).")
                    return
                q.text = dlg.question()
            self._last_question = q
            self.window.set_question(self._shown(q.text))
            self.dashboard.set_question(self._shown(q.text))
            self._watch_for_late_words()
            if target in ("api", "both"):
                self.dupes.record_sent(q.text)
                self._submit(q, pressed_at)
                if target == "api" and q.since_last is not None:
                    self.buffer.mark_sent("api", q.mark)
            if target in ("chatgpt", "both"):
                if target == "chatgpt":
                    self.window.set_answer("_Sending to ChatGPT — the answer appears in the ChatGPT window._")
                if self._send_to_chatgpt(self._chatgpt_message(q), sent_text=q.text, question=q):
                    self._last_destination = self._destination("chatgpt")
                    return  # _busy is cleared when the ChatGPT result arrives
        finally:
            if not self._chatgpt_busy:
                self._busy = False
                self._pressed_at = None

    @staticmethod
    def _shown(text: str, limit: int = 300) -> str:
        """The end of a long text, for the small labels in our windows."""
        return text if len(text) <= limit else "…" + text[-limit:]

    def _destination(self, target: str) -> str:
        """Whose bookmark counts: each ChatGPT conversation has its own."""
        return "api" if target == "api" else (self._bound or (0, ""))[1]

    def _destination_known(self, target: str) -> bool:
        """Ask for the conversation first if that decides which captions are new to it."""
        try:
            if target != "api":
                self._check_new_chat()
        except ChromeNotResponding as exc:
            self._status(f"Not sent: {exc}", error=True)
            return False
        if (target == "api" or self._bound is not None or self.settings.send_mode != "new_captions"
                or not self.buffer.has_marks):
            return True
        try:
            if self._confirm_conversation() is not None:
                return True
            self._status("Not sent: ChatGPT conversation not confirmed.")
        except ChromeNotResponding as exc:
            self._status(f"Not sent: {exc}", error=True)
        return False

    def _note(self, note: str, target: str) -> None:
        if self.settings.save_captions:
            try:
                self.caption_file.append_note(note, target)
            except OSError:
                pass

    def _capture_question(self, target: str) -> CapturedQuestion | None:
        s = self.settings
        # With question_from_anyone, my own captions are not skipped when picking the question.
        selection_selves = () if s.question_from_anyone else s.self_speaker_names
        t0 = time.perf_counter()
        if s.send_mode == "new_captions":
            q = self.buffer.build_new_question(self._destination(target))
            if q is None and self.buffer.paragraphs():
                hint = " Ctrl+Shift+R sends the last message again." if self._last_question else ""
                self._status("Nothing new to send yet (only words like \"okay\" at most)." + hint)
                self._note("Not sent: nothing new, or only words like okay.", target)
                return None
        elif s.send_mode == "screen_lines":
            from app.capture.screen_lines import estimate_lines, screen_lines_question
            # Real line breaks from Chrome; an estimate for Live Captions / OCR or if Chrome gave none.
            lines = self.worker.last_screen_lines or estimate_lines(
                self.worker.last_page_blocks or self.buffer.paragraphs())
            q = screen_lines_question(lines, s.screen_line_count)
        elif s.send_mode == "last_sentences":
            from app.capture.caption_buffer import last_sentences_question
            # What the page shows now; the buffer when the source gave no page blocks.
            q = last_sentences_question(self.worker.last_page_blocks or self.buffer.paragraphs(),
                                        s.last_sentence_count)
        elif s.send_mode == "page_captions":
            from app.capture.caption_buffer import page_captions_question
            q = page_captions_question(self.worker.last_page_blocks, s.page_caption_max_chars)
        elif s.send_mode == "recent_captions":
            q = self.buffer.build_recent_question(s.recent_caption_seconds)
        else:
            q = self.buffer.build_question(s.question_paragraphs, selection_selves, s.include_context_paragraphs,
                                           last_sentence_only=s.send_mode == "latest_question",
                                           max_question_chars=s.max_question_chars)
        extract_ms = (time.perf_counter() - t0) * 1000
        self.perf.record(PerfTracker.EXTRACT, extract_ms)
        log.info("Question extraction: %.1f ms", extract_ms)
        if q is None:
            msg = "No captions captured yet."
            if self._capture_status and self._capture_status.message:
                msg += f"\n\n{self._capture_status.message}"
            if s.save_captions:
                try:
                    self.caption_file.append_note("Ctrl+Enter pressed, but no captions were captured. "
                                                  + msg.replace("\n\n", " Status: "), target)
                except OSError:
                    pass
            self.window.set_question("—")
            self.window.show_error(msg)
            self.dashboard.set_send_status("Not sent")
            self.dashboard.set_error(msg)
            self._ensure_visible()
            return None
        if s.save_captions:  # saved first, before anything is sent
            try:
                self.caption_file.append(q, target)
            except OSError as exc:
                log.warning("Could not save caption file: %s", exc)
                self.window.set_status("error", f"Could not save the caption file: {exc.strerror or exc}")
        if s.save_transcript:
            try:
                self.caption_file.write_transcript(self.buffer.transcript_text())
            except OSError as exc:
                log.warning("Could not save transcript file: %s", exc)
                self.window.set_status("error", f"Could not save the transcript file: {exc.strerror or exc}")
        return q

    # ------------------------------------------------------------ ChatGPT
    def send_question_to_chatgpt(self) -> None:
        """Capture the latest question and paste it into ChatGPT (regardless of answer_target)."""
        self.ask(target=self.target_override or "chatgpt")

    def _chatgpt_message(self, q: CapturedQuestion) -> str:
        return self._chatgpt_question_text(q)

    def _chatgpt_question_text(self, q: CapturedQuestion) -> str:
        return build_chatgpt_question(q)

    def prime_chatgpt(self) -> None:
        """Paste the one-time setup (answer style, resume, job description) into ChatGPT."""
        s = self.settings
        self._send_to_chatgpt(build_chatgpt_primer(self.context.build(s), s.answer_style))

    def _confirm_conversation(self) -> tuple[int, str] | None:
        """The (window, conversation) to send to; asks once per session (spec: confirm destination).

        Raises ChromeNotResponding if Chrome does not say which conversation is open.
        """
        s = self.settings
        self._check_new_chat()
        if self._bound is not None:
            return self._bound
        target = self.chatgpt.resolve_target(s.chatgpt_hwnd)
        if target is None and chrome_unresponsive():
            raise ChromeNotResponding(CHROME_BUSY_TEXT)
        if target is None:
            return (s.chatgpt_hwnd, "")  # the bridge reports "no ChatGPT window" itself
        conversation = self.chatgpt.current_conversation(target)
        if s.confirm_conversation:
            box = QMessageBox(
                QMessageBox.Question, "Confirm ChatGPT conversation",
                f"Send interview questions to this ChatGPT conversation for this session?\n\n"
                f"Window: {target.title}\nConversation: {conversation}\n\n"
                "Questions are only sent while this conversation stays open in that window.",
                QMessageBox.Yes | QMessageBox.No)
            box.setWindowFlag(Qt.WindowStaysOnTopHint, True)  # the dashboard is on top too
            box.exec()
            if box.clickedButton() is None or box.standardButton(box.clickedButton()) != QMessageBox.Yes:
                return None
        self._bind(target.hwnd, conversation, target.title)
        return self._bound

    def _bind(self, hwnd: int, conversation: str, title: str = "") -> None:
        self._bound = (hwnd, conversation)
        self.dashboard.set_conversation(f"{conversation}  —  {title}" if title else conversation)
        log.info("ChatGPT conversation bound for this session")

    # A new chat is just "chatgpt.com" until its first message; then ChatGPT gives it the address
    # chatgpt.com/c/<id>. It is still the same chat, so the session has to move along with it.
    def _check_new_chat(self) -> None:
        """If the confirmed new chat has an id by now, use it. Raises ChromeNotResponding."""
        if self._bound is None or not is_new_chat(self._bound[1]):
            return
        target = self.chatgpt.resolve_target(self._bound[0])
        if target is None or target.hwnd != self._bound[0]:
            return  # the bridge reports it
        shown = self.chatgpt.current_conversation(target)
        if not has_chat_id(shown):
            return
        if time.monotonic() < self._new_chat_until:
            self._on_chat_got_id(target.hwnd, shown, target.title)
        else:  # not right after our own paste: it could be another chat, so ask again
            self._bound = None

    def _follow_new_chat(self) -> None:
        """After a paste into a new chat: watch for its address on a worker thread."""
        self._new_chat_until = time.monotonic() + self.NEW_CHAT_FOLLOW_S
        if self._following:
            return
        self._following = True
        bound = self._bound

        def run():
            try:
                while self._bound == bound and not self._quitting and time.monotonic() < self._new_chat_until:
                    time.sleep(self.NEW_CHAT_POLL_S)
                    target = self.chatgpt.resolve_target(bound[0])
                    if target is None or target.hwnd != bound[0]:
                        continue
                    try:
                        shown = self.chatgpt.current_conversation(target)
                    except ChromeNotResponding:
                        continue
                    if has_chat_id(shown):
                        self.bridge.chat_got_id.emit(target.hwnd, shown, target.title)
                        return
            except RuntimeError:
                pass  # the app closed meanwhile
            except Exception:
                log.exception("Could not follow the new ChatGPT chat")
            finally:
                self._following = False

        threading.Thread(target=run, name="FollowNewChat", daemon=True).start()

    @Slot(int, str, str)
    def _on_chat_got_id(self, hwnd: int, conversation: str, title: str) -> None:
        if self._bound is None or self._bound[0] != hwnd or not is_new_chat(self._bound[1]):
            return  # another conversation was chosen meanwhile
        old = self._bound[1]
        self.buffer.move_mark(old, conversation)
        if self._last_destination == old:
            self._last_destination = conversation
        self._bind(hwnd, conversation, title)

    def bind_current_conversation(self) -> None:
        target = self.chatgpt.resolve_target(self.settings.chatgpt_hwnd)
        if target is None:
            self._status(CHROME_BUSY_TEXT if chrome_unresponsive() else "No ChatGPT window found.", error=True)
            return
        try:
            conversation = self.chatgpt.current_conversation(target)
        except ChromeNotResponding as exc:
            self._status(str(exc), error=True)
            return
        self._bind(target.hwnd, conversation, target.title)
        self._status("ChatGPT conversation selected for this session.")

    def _send_to_chatgpt(self, text: str, sent_text: str = "", question: CapturedQuestion | None = None) -> bool:
        """Start a paste into ChatGPT on a worker thread. Returns False if nothing was started."""
        if self.target_override == "api":  # every ChatGPT paste goes through here
            self._status("Test mode: nothing is pasted into ChatGPT.")
            return False
        if self._chatgpt_busy:
            return False
        try:
            bound = self._confirm_conversation()
        except ChromeNotResponding as exc:
            self._status(f"Not sent: {exc}", error=True)
            return False
        if bound is None:
            self._status("Not sent: ChatGPT conversation not confirmed.")
            return False
        self._chatgpt_busy = True
        self._pending_sent_text = sent_text
        self._pending_question = question
        clipboard = QGuiApplication.clipboard()
        saved = snapshot_clipboard(clipboard)
        clipboard.setText(text)
        self._clipboard_restore = (saved, text)
        self.window.set_status("generating", "Sending to ChatGPT…")
        s = self.settings
        meeting_hwnd = self.worker.current_hwnd()
        hwnd, conversation = bound

        def run():
            try:
                res = self.chatgpt.send(hwnd or s.chatgpt_hwnd, meeting_hwnd, s.chatgpt_auto_send,
                                        s.chatgpt_restore_focus, expected_conversation=conversation, message=text)
            except Exception as exc:
                log.exception("ChatGPT send failed")
                res = SendResult(False, f"ChatGPT send failed: {type(exc).__name__}")
            self.bridge.chatgpt_result.emit(res)

        threading.Thread(target=run, name="ChatGPTSend", daemon=True).start()
        return True

    @Slot(object)
    def _on_chatgpt_result(self, res: SendResult) -> None:
        ok, message = res.ok, res.message
        self._chatgpt_busy = False
        self._busy = False
        if res.focus_ms is not None:
            self.perf.record(PerfTracker.FOCUS, res.focus_ms)
        if res.paste_ms is not None:
            self.perf.record(PerfTracker.PASTE, res.paste_ms)
        if not ok:  # the chat address in the message is not logged
            log.info("ChatGPT send failed: %s", re.sub(r"\([^)]*\)", "(...)", message))
        log.info("ChatGPT send: %s (focus %s ms, paste %s ms)", "ok" if ok else "failed",
                 f"{res.focus_ms:.0f}" if res.focus_ms is not None else "-",
                 f"{res.paste_ms:.0f}" if res.paste_ms is not None else "-")
        if self._pressed_at is not None:
            log.info("Time since Ctrl+Enter: %.0f ms (caption wait %.0f, find chat %.0f, key release %.0f, whole paste %.0f)",
                     (time.perf_counter() - self._pressed_at) * 1000, self._caption_wait_ms, res.find_ms or 0,
                     res.keys_ms or 0, res.total_ms or 0)
            self._pressed_at = None
        if ok and self._pending_sent_text:
            self.dupes.record_sent(self._pending_sent_text)
        q = self._pending_question
        if ok and q is not None and q.since_last is not None:
            self.buffer.mark_sent(self._destination("chatgpt"), q.mark)
        if ok and self._bound is not None and is_new_chat(self._bound[1]):
            self._follow_new_chat()
        self._pending_sent_text, self._pending_question = "", None
        self._status(message, error=not ok)
        self._update_metrics()
        if not ok:
            self.window.show_error(message)
            self._ensure_visible()
        # Put the user's previous clipboard back once the paste has happened.
        saved, text = self._clipboard_restore
        self._clipboard_restore = (None, None)

        def restore():
            cb = QGuiApplication.clipboard()
            if saved is not None and cb.text() == text:
                cb.setMimeData(saved)
        QTimer.singleShot(1500, restore)

    def regenerate(self) -> None:
        """Send the last question again on purpose (no duplicate check)."""
        if self._last_question is None:
            self.ask()
            return
        target = self.target_override or self.settings.answer_target
        if target in ("chatgpt", "both"):
            q = self._last_question
            # If its first paste failed, this one moves the bookmark; not in another conversation, though.
            same = self._last_destination == self._destination("chatgpt")
            self._send_to_chatgpt(self._chatgpt_message(q), sent_text=q.text, question=q if same else None)
        if target in ("api", "both"):
            self._submit(self._last_question, time.perf_counter())

    def _submit(self, q: CapturedQuestion, pressed_at: float) -> None:
        s = self.settings
        ctx = self.context.build(s)
        system = self.prompts.get(ctx, s.answer_mode)
        rid = self.engine.next_request_id()
        self._generating_id = rid
        self.window.set_question(q.text)
        self.window.clear_answer("_Generating…_")
        self.window.set_status("generating", "Generating answer…")
        self._ensure_visible()
        self.engine.submit(AnswerRequest(
            request_id=rid, system_prompt=system, user_prompt=build_user_prompt(q, tuple(s.self_speaker_names)),
            model=s.model,
            max_output_tokens=max(MAX_OUTPUT_TOKENS.get(s.answer_mode, 700), s.max_output_tokens),
            reasoning_effort=s.reasoning_effort, pressed_at=pressed_at))
        log.info("Question captured (%d paragraphs, %d chars) -> request %d",
                 len(q.paragraphs), len(q.text), rid)

    def copy_answer(self) -> None:
        text = self.window.answer_text().strip()
        if text:
            QGuiApplication.clipboard().setText(text)
            self.window.set_status("info", "Answer copied to clipboard")

    def toggle_window(self) -> None:
        if self.window.isVisible():
            self.window.hide()
        elif self._answer_window_used():
            self._ensure_visible()
        else:
            self.show_dashboard()

    def _ensure_visible(self) -> None:
        """Make the window that shows results visible, without taking focus from Meet."""
        if not self._answer_window_used():
            if not self.dashboard.isVisible():
                self.dashboard.setAttribute(Qt.WA_ShowWithoutActivating, True)
                self.dashboard.show()
                self.dashboard.setAttribute(Qt.WA_ShowWithoutActivating, False)
            return
        if not self.window.isVisible():
            self.window.show()  # WA_ShowWithoutActivating: does not steal focus from Meet
        if self.window.isMinimized():
            self.window.showNormal()

    def toggle_pause(self) -> None:
        paused = not self.worker.paused
        self.worker.set_paused(paused)
        self.window.set_paused(paused)
        self.dashboard.set_paused(paused)

    def _set_answer_mode(self, mode: str) -> None:
        self.settings.answer_mode = mode
        self.store.save(self.settings)

    # ----------------------------------------------------------- callbacks
    @Slot(object)
    def _on_capture_status(self, st: CaptureStatus) -> None:
        self._capture_status = st
        self.dashboard.set_capture(st.state, st.method, st.message, st.receiving, st.window_title)
        self.window.set_capture_indicator(st.state, st.method, st.receiving)
        if self._generating_id and self._generating_id == self.engine.current_id:
            return  # keep "Generating" visible; indicator still updates
        label = STATUS_TEXT.get(st.state, st.state)
        if st.state == "monitoring" and not st.receiving:
            label = "Connected"
        self.window.set_status(st.state, f"{label} — {st.message}" if st.message else label)

    @Slot(object)
    def _on_hotkey_results(self, results: list[RegistrationResult]) -> None:
        failed = [r for r in results if not r.ok]
        if failed:
            text = "; ".join(f"{r.hotkey} ({r.action}): {r.error}" for r in failed)
            self.window.set_status("error", f"Hotkey problem — {text}. Change it in Settings → Hotkeys.")

    def _is_current(self, rid: int) -> bool:
        return rid == self.engine.current_id

    @Slot(int)
    def _on_ai_started(self, rid: int) -> None:
        pass

    @Slot(int, float)
    def _on_ai_first(self, rid: int, ms: float) -> None:
        self.perf.record(PerfTracker.FIRST_TOKEN, ms)
        if self._is_current(rid):
            self.window.clear_answer("")

    @Slot(int, str)
    def _on_ai_delta(self, rid: int, text: str) -> None:
        if self._is_current(rid):
            self.window.append_answer(text)

    @Slot(int, float, str)
    def _on_ai_done(self, rid: int, total_ms: float, full: str) -> None:
        self.perf.record(PerfTracker.TOTAL, total_ms)
        if self._is_current(rid):
            self.window.set_answer(full)
            self._generating_id = 0
            self.window.set_status("receiving", f"Answer ready ({total_ms / 1000:.1f}s). Ctrl+Enter for the next question.")
            self._update_metrics()

    @Slot(int, str)
    def _on_ai_error(self, rid: int, message: str) -> None:
        if self._is_current(rid):
            self._generating_id = 0
            self.window.show_error(message)
            self.window.set_status("error", "Error — " + message)

    @Slot(bool, str)
    def _on_check_result(self, ok: bool, message: str) -> None:
        if not ok:  # startup model check in OpenAI API mode
            self.window.show_error(message)

    def _update_metrics(self) -> None:
        p = self.perf
        parts = [f"capture {p.summary(PerfTracker.CAPTURE).fmt()}"]
        ocr = p.summary(PerfTracker.OCR)
        if ocr.count:
            parts.append(f"OCR {ocr.fmt()}")
        for name, label in ((PerfTracker.EXTRACT, "extract"), (PerfTracker.FOCUS, "focus"),
                            (PerfTracker.PASTE, "paste"), (PerfTracker.SUBMIT, "submit"),
                            (PerfTracker.FIRST_TOKEN, "first text"), (PerfTracker.TOTAL, "total")):
            m = p.summary(name)
            if m.count:
                parts.append(f"{label} {m.fmt()}")
        text = " · ".join(parts)
        self.window.set_metrics(text)
        self.dashboard.set_metrics(text)

    # ------------------------------------------------------------ settings
    def open_settings(self) -> None:
        from app.gui.settings_window import SettingsDialog
        if self._settings_dialog is not None:
            self._settings_dialog.raise_()
            return
        dlg = SettingsDialog(self.settings, None, window_lister=list_chrome_windows,
                             current_hwnd=self.worker.current_hwnd(), chatgpt_lister=find_chatgpt_windows)
        dlg.prime_chatgpt_requested.connect(self.prime_chatgpt)
        self._settings_dialog = dlg
        try:
            if dlg.exec():
                self.apply_settings(dlg.s, key_changed=dlg.api_key_changed)
        finally:
            self._settings_dialog = None

    def apply_settings(self, new: Settings, key_changed: bool = False) -> None:
        old = self.settings
        self.settings = new
        self.store.save(new)
        set_level(new.log_level)
        self.caption_file = CaptionFileWriter(new.captions_folder)
        self.buffer._finalize_after = new.paragraph_finalize_s
        self.dupes.min_interval_s = new.min_send_interval_s
        self.dupes.threshold = new.duplicate_similarity
        if new.chatgpt_hwnd != old.chatgpt_hwnd:
            self._bound = None  # a different ChatGPT window: confirm the conversation again
            self.dashboard.set_conversation("not confirmed yet (asked on the first send)")
        self.dashboard.set_toggles(new.chatgpt_auto_send, new.review_before_send)
        self._show_ocr_status()
        self.window.apply_appearance(new.theme, new.font_size, new.opacity)
        self.dashboard.set_answer_window_available(self._answer_window_used())
        if not self._answer_window_used():
            self.window.hide()
        elif new.answer_target != old.answer_target:
            self._ensure_visible()
        self.window.set_answer_mode(new.answer_mode)
        if key_changed or new.base_url != old.base_url or new.request_timeout_s != old.request_timeout_s:
            self.engine.reset_backend()
        if new.hotkeys != old.hotkeys:
            self.hotkeys.set_bindings(self._hotkey_bindings())
        self.worker.reconfigure(new)
        if new.chatgpt_keep_on_top != old.chatgpt_keep_on_top or new.chatgpt_hwnd != old.chatgpt_hwnd:
            if old.chatgpt_keep_on_top:
                self.chatgpt.set_topmost(old.chatgpt_hwnd, False)
            if new.chatgpt_keep_on_top:
                self.chatgpt.set_topmost(new.chatgpt_hwnd, True)
        log.info("Settings applied")

    # ------------------------------------------------------------ dashboard
    def _connect_dashboard(self) -> None:
        d = self.dashboard
        d.select_region_clicked.connect(self.select_caption_region)
        d.live_captions_clicked.connect(self.use_live_captions)
        d.end_interview_clicked.connect(self.end_interview)
        d.refresh_chatgpt_clicked.connect(self.refresh_chatgpt_windows)
        d.chatgpt_window_chosen.connect(self._choose_chatgpt_window)
        d.bind_conversation_clicked.connect(self.bind_current_conversation)
        d.auto_submit_toggled.connect(lambda on: self._set_flag("chatgpt_auto_send", on))
        d.review_toggled.connect(lambda on: self._set_flag("review_before_send", on))
        d.send_setup_clicked.connect(self.prime_chatgpt)
        d.settings_clicked.connect(self.open_settings)
        d.toggle_answer_window_clicked.connect(self.toggle_window)
        d.send_now_clicked.connect(lambda: self.ask())
        d.pause_clicked.connect(self.toggle_pause)
        d.closed.connect(self.quit)
        d.on_top_toggled.connect(lambda on: self._set_flag("dashboard_on_top", on))
        d.set_on_top(self.settings.dashboard_on_top)
        d.set_toggles(self.settings.chatgpt_auto_send, self.settings.review_before_send)
        d.set_conversation("not confirmed yet (asked on the first send)")
        self.bridge.buffer_changed.connect(self._on_buffer_changed)

    def show_dashboard(self) -> None:
        self.dashboard.showNormal()
        self.dashboard.raise_()

    def _set_flag(self, name: str, value: bool) -> None:
        setattr(self.settings, name, value)
        self.store.save(self.settings)
        log.info("%s = %s", name, value)

    @Slot()
    def _on_buffer_changed(self) -> None:
        paras = self.buffer.paragraphs()
        if paras:
            p = paras[-1]
            self.dashboard.set_caption(f"{p.speaker}: {p.text}" if p.speaker else p.text)

    def refresh_chatgpt_windows(self) -> None:
        """Update the window list. Searches on a worker thread: Chrome can be slow to answer."""
        if self._finding_windows:
            return
        self._finding_windows = True

        def run():
            try:
                wins = find_chatgpt_windows()
            except Exception:
                log.exception("ChatGPT window search failed")
                wins = []
            try:
                self.bridge.chatgpt_windows.emit(wins, chrome_unresponsive())
            except RuntimeError:
                pass  # the app closed meanwhile

        threading.Thread(target=run, name="FindChatGPT", daemon=True).start()

    @Slot(object, bool)
    def _on_chatgpt_windows(self, wins: list, unresponsive: bool) -> None:
        self._finding_windows = False
        self.dashboard.set_chatgpt_windows(wins, self.settings.chatgpt_hwnd)
        if unresponsive:
            self._status(CHROME_BUSY_TEXT + " Then click Refresh.", error=True)

    def _choose_chatgpt_window(self, hwnd: int) -> None:
        self.settings.chatgpt_hwnd = hwnd
        self.store.save(self.settings)
        self._bound = None
        self.dashboard.set_conversation("not confirmed yet (asked on the first send)")

    # ------------------------------------------------------------ transcript
    def save_full_transcript(self):
        """Write the whole interview so far to the transcript file. Returns its path, or None if empty."""
        st = self._capture_status
        path = self.transcript.save(self.buffer.all_paragraphs(), self.buffer.now(),
                                    meeting=st.window_title if st else "",
                                    source=st.method if st else "")
        if path is not None:
            self._transcript_saved_version = self.buffer.version
        return path

    def _autosave_transcript(self) -> None:
        if self.buffer.version == self._transcript_saved_version:
            return
        try:
            path = self.save_full_transcript()
            if path:
                log.info("Transcript autosaved (%s)", path.name)
        except OSError as exc:
            log.warning("Transcript autosave failed: %s", exc)

    def end_interview(self) -> None:
        """Save the whole interview transcript and show it."""
        try:
            path = self.save_full_transcript()
        except OSError as exc:
            self._status(f"Could not save the transcript: {exc}", error=True)
            return
        if path is None:
            self._status("No captions recorded yet — nothing to save.")
            return
        self._status(f"Interview transcript saved: {path}")
        from app.gui.transcript_dialog import TranscriptDialog
        dlg = TranscriptDialog(path, path.read_text(encoding="utf-8-sig"))
        dlg.new_interview_requested.connect(self.start_new_interview)
        self._transcript_dialog = dlg  # keep a reference: the dialog is not modal
        dlg.show()
        dlg.raise_()

    def start_new_interview(self) -> None:
        self.worker.forget_captions()  # also clears the buffer
        self._last_question = None     # Ctrl+Shift+R must not resend the previous interview's question
        self.dupes.reset()
        self.transcript = InterviewTranscript()
        self._transcript_saved_version = self.buffer.version
        self.dashboard.set_caption("")
        self.dashboard.set_question("")
        self.window.set_question("—")
        self._status("Ready for a new interview — captions cleared.")
        log.info("New interview started")

    def use_live_captions(self) -> None:
        """Dashboard button: open Windows Live Captions and read captions from it."""
        from app.capture.livecaptions_capture import start_live_captions
        if not start_live_captions():
            self._status("Windows Live Captions is not available on this PC (Windows 11 22H2 or newer).",
                         error=True)
            return
        if self.settings.capture_mode != "livecaptions":
            self.settings.capture_mode = "livecaptions"
            self.store.save(self.settings)
            self.worker.reconfigure(self.settings)
        self._status("Using Windows Live Captions. Set its language in Live Captions → Settings → Language.")

    def select_caption_region(self) -> None:
        from app.gui.region_selector import select_caption_region
        region = select_caption_region(self.dashboard, self.worker.current_hwnd(), self.settings.ocr_region)
        if region is not None:
            self.settings.ocr_region = region
            self.store.save(self.settings)
            self.worker.reconfigure(self.settings)
            self._status("Caption region saved.")

    def _show_ocr_status(self) -> None:
        from app.capture.ocr_capture import ocr_language_status
        r = self.settings.ocr_region
        region = "region selected" if r.calibrated else "region not selected"
        self.dashboard.set_ocr_info(f"{ocr_language_status(self.settings.ocr_language)}; {region}")

    # ------------------------------------------------------------ geometry
    def _restore_geometry(self) -> None:
        g = self.settings.window_geometry
        if len(g) == 4:
            x, y, w, h = g
            screen = QGuiApplication.screenAt(QPoint(x + 20, y + 20))
            if screen is not None:  # monitor still exists
                self.window.setGeometry(x, y, max(w, 320), max(h, 300))
                return
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.window.move(screen.right() - self.window.width() - 24, screen.top() + 80)

    def _save_geometry(self) -> None:
        g = self.window.geometry()
        self.settings.window_geometry = [g.x(), g.y(), g.width(), g.height()]
        try:
            self.store.save(self.settings)
        except Exception:
            log.exception("Could not save settings")


def diagnostics_dir():
    d = app_home() / "diagnostics"
    d.mkdir(parents=True, exist_ok=True)
    return d
