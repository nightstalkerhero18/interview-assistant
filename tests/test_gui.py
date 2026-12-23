"""Offscreen smoke tests for the PySide6 widgets (no display needed)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.config.settings import OcrRegion, Settings, SettingsStore  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_floating_window_streaming_render(qapp):
    from app.gui.floating_window import FloatingWindow
    w = FloatingWindow(theme="dark", font_pt=13, opacity=0.9, no_activate=True)
    w.set_question("Jane: What is CQRS?")
    w.clear_answer("")
    for chunk in ["**CQRS**", "\n\nIt separates ", "reads from writes."]:
        w.append_answer(chunk)
    w._flush_answer()
    assert "separates reads from writes" in w.answer_view.toPlainText()
    w.set_capture_indicator("receiving", "Windows Accessibility", True)
    assert w.method_label.text() == "Windows Accessibility"
    w.apply_appearance("light", 10, 0.5)
    assert abs(w.windowOpacity() - 0.5) < 0.01


def test_settings_dialog_save_roundtrip(qapp, tmp_path):
    from app.gui.settings_window import SettingsDialog
    s = Settings(company_name="Acme", capture_interval_ms=300, answer_target="chatgpt")
    dlg = SettingsDialog(s, window_lister=lambda: [])
    dlg.company.setText("Globex")
    dlg.hk_ask.setText("ctrl+alt+enter")
    assert dlg.send_what.currentData() == "new_captions" and not dlg.line_count.isEnabled()
    dlg.send_what.setCurrentIndex(dlg.send_what.findData("screen_lines"))
    dlg.line_count.setValue(2)
    dlg.capture_mode.setCurrentIndex(dlg.capture_mode.findData("livecaptions"))
    dlg._save()
    assert dlg.result() == QDialog.Accepted
    assert dlg.s.company_name == "Globex"
    assert dlg.s.hotkeys.ask == "ctrl+alt+enter"
    assert (dlg.s.send_mode, dlg.s.screen_line_count, dlg.s.capture_mode) == ("screen_lines", 2, "livecaptions")
    assert dlg.s.capture_interval_ms == 300  # options no longer shown keep their values
    assert s.company_name == "Acme"  # original untouched until applied
    store = SettingsStore(tmp_path / "settings.json")
    store.save(dlg.s)
    assert store.load().company_name == "Globex"
    assert "api_key" not in (tmp_path / "settings.json").read_text()


def test_settings_dialog_saves_pasted_job_description(qapp):
    from app.gui.settings_window import SettingsDialog
    dlg = SettingsDialog(Settings(job_description_file=r"C:\missing\jd.pdf"), window_lister=lambda: [])
    dlg.jd_text.setPlainText("  Senior Backend Engineer\nGo, Kubernetes, PostgreSQL  ")
    dlg._save()  # the missing file is not an error: the pasted text is used instead
    assert dlg.result() == QDialog.Accepted
    assert dlg.s.job_description_text == "Senior Backend Engineer\nGo, Kubernetes, PostgreSQL"


def test_settings_dialog_rejects_bad_hotkey(qapp, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from app.gui.settings_window import SettingsDialog
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    dlg = SettingsDialog(Settings(), window_lister=lambda: [])
    dlg.hk_pause.setText("enter")  # no modifier
    dlg._save()
    assert dlg.result() != QDialog.Accepted


def test_region_calibration_dialog(qapp):
    from PySide6.QtCore import QRect

    from app.gui.settings_window import RegionCalibrationDialog
    img = Image.new("RGB", (1600, 900), "gray")
    dlg = RegionCalibrationDialog(img, OcrRegion())
    lw, lh = dlg._label.width(), dlg._label.height()
    dlg._label.selection = QRect(int(lw * 0.1), int(lh * 0.7), int(lw * 0.6), int(lh * 0.2))
    dlg._ok()
    r = dlg.region
    assert r.calibrated
    assert abs(r.left - 0.1) < 0.01 and abs(r.top - 0.7) < 0.01
    assert abs(r.width - 0.6) < 0.01 and abs(r.height - 0.2) < 0.01


def test_settings_corrupt_file_falls_back(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json", encoding="utf-8")
    s = SettingsStore(p).load()
    assert s.model and s.capture_interval_ms == 250
    assert (tmp_path / "settings.corrupt.json").exists()


def test_settings_validation_clamps():
    s = Settings.from_dict({"capture_interval_ms": 1, "opacity": 5, "answer_mode": "huge",
                            "hotkeys": {"ask": "alt+a", "bogus": 1}, "ocr_region": {"left": 2}})
    assert s.capture_interval_ms == 50 and s.opacity == 1.0 and s.answer_mode == "standard"
    assert s.hotkeys.ask == "alt+a"
    assert 0 <= s.ocr_region.left < 1


def test_settings_dialog_chatgpt_fields(qapp):
    from app.chatgpt.bridge import ChatGPTWindow
    from app.gui.settings_window import SettingsDialog
    dlg = SettingsDialog(Settings(), window_lister=lambda: [],
                         chatgpt_lister=lambda: [ChatGPTWindow(4242, "ChatGPT", "desktop")])
    dlg.chatgpt_combo.setCurrentIndex(dlg.chatgpt_combo.findData(4242))
    dlg.auto_send.setChecked(True)
    dlg.keep_on_top.setChecked(True)
    dlg._save()
    assert dlg.result() == QDialog.Accepted
    s = dlg.s
    assert (s.chatgpt_hwnd, s.chatgpt_auto_send, s.chatgpt_keep_on_top) == (4242, True, True)
    assert s.hotkeys.send_chatgpt == "ctrl+shift+enter"


def test_ctrl_enter_waits_for_last_caption_words(qapp):
    """Meet shows words late; Ctrl+Enter must not grab the caption before the last sentence lands."""
    import time as _time
    from types import SimpleNamespace

    from PySide6.QtCore import QEventLoop, QObject, QTimer

    from app.capture.caption_buffer import CaptionBlock, CaptionBuffer
    from app.controller import AppController

    class Host(QObject):
        MAX_CAPTION_WAIT_S = AppController.MAX_CAPTION_WAIT_S

    host = Host()
    host.settings = SimpleNamespace(capture_mode="auto", caption_settle_ms=300, caption_min_wait_ms=0)
    host.buffer = CaptionBuffer()
    host.window = SimpleNamespace(set_status=lambda *a: None)
    host.dashboard = SimpleNamespace(set_send_status=lambda *a: None)
    host.buffer.update([CaptionBlock("Since when. Did you learn Python?", "You")])
    seen = []
    AppController._after_captions_settle(host, lambda: seen.append(host.buffer.paragraphs()[-1].text))
    # the last sentence arrives 150 ms after the key press
    QTimer.singleShot(150, lambda: host.buffer.update(
        [CaptionBlock("Since when. Did you learn Python? How old are you?", "You")]))
    loop = QEventLoop()
    QTimer.singleShot(900, loop.quit)
    loop.exec()
    assert seen and seen[0].endswith("How old are you?")

    # captions already quiet: runs immediately
    host.buffer.last_content_change = _time.monotonic() - 5
    ran = []
    AppController._after_captions_settle(host, lambda: ran.append(1))
    assert ran == [1]


def test_ctrl_enter_waits_even_when_captions_look_quiet(qapp):
    """Real call 17:26:02: press came before Meet showed ANY of the last sentence; it was sent 2 ms later."""
    import time as _time
    from types import SimpleNamespace

    from PySide6.QtCore import QEventLoop, QObject, QTimer

    from app.capture.caption_buffer import CaptionBlock, CaptionBuffer
    from app.controller import AppController

    class Host(QObject):
        MAX_CAPTION_WAIT_S = AppController.MAX_CAPTION_WAIT_S

    host = Host()
    host.settings = SimpleNamespace(capture_mode="auto", caption_settle_ms=200, caption_min_wait_ms=600)
    host.buffer = CaptionBuffer()
    host.window = SimpleNamespace(set_status=lambda *a: None)
    host.dashboard = SimpleNamespace(set_send_status=lambda *a: None)
    host.buffer.update([CaptionBlock("How is it going? What is your name?", "You")])
    host.buffer.last_content_change = _time.monotonic() - 5   # captions quiet for 5 s at the press
    seen = []
    AppController._after_captions_settle(host, lambda: seen.append(host.buffer.paragraphs()[-1].text))
    assert seen == []  # did not send instantly
    QTimer.singleShot(400, lambda: host.buffer.update(
        [CaptionBlock("How is it going? What is your name? Since when have you studied English?", "You")]))
    loop = QEventLoop()
    QTimer.singleShot(1200, loop.quit)
    loop.exec()
    assert seen and seen[0].endswith("Since when have you studied English?")


def test_chatgpt_mode_has_one_window(tmp_path):
    """With answers in ChatGPT, only the dashboard is shown; errors go there too."""
    from app.config.settings import SettingsStore
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    s = store.load()
    s.captions_folder = str(tmp_path / "caps")
    store.save(s)
    c = AppController(app, store, simulate=True, fake_ai=False)
    try:
        assert c.settings.answer_target == "chatgpt"
        c.worker.start = lambda: None
        c.hotkeys.start = lambda: None
        c.start()
        assert c.dashboard.isVisible() and not c.window.isVisible()
        assert c.dashboard.answer_btn.isHidden()
        c.dashboard.hide()
        c._ensure_visible()  # e.g. "no captions" error after Ctrl+Enter
        assert c.dashboard.isVisible() and not c.window.isVisible()
        c.toggle_pause()
        assert c.dashboard.pause_btn.text() == "Resume capture"
    finally:
        c.dashboard.hide()
        c.engine.shutdown()


# ------------------------------------------------------------- dashboard views
def _dashboard():
    from app.gui.main_window import DashboardWindow
    d = DashboardWindow()
    d.show()
    return d


def test_compact_view_shows_only_the_interview_part(qapp):
    d = _dashboard()
    full = d.size()
    d.view_btn.click()
    assert d.compact and d.view_btn.text() == "Full view"
    for w in (d.capture_label, d.chatgpt_combo, d.auto_submit, d.metrics_label, d.answer_btn):
        assert not w.isVisible()
    for w in (d.status_label, d.caption_label, d.question_label, d.send_label, d.error_label, d.pause_btn, d.on_top):
        assert w.isVisible()
    assert d.height() < full.height() - 200
    d.set_capture("receiving", "Windows Live Captions", "Reading", True, "")
    assert d.status_label.text() == "Receiving captions"
    d.set_question("word " * 100)
    d.view_btn.click()
    assert not d.compact and d.size() == full and d.chatgpt_combo.isVisible()
    d.set_question("word " * 100 + "Why?")
    assert d.question_label.text().endswith("Why?") and len(d.question_label.text()) < 120
    d.hide()


def test_keep_on_top_can_be_switched_without_hiding_the_window(qapp):
    from PySide6.QtCore import Qt
    d = _dashboard()
    seen = []
    closed = []
    d.on_top_toggled.connect(seen.append)
    d.closed.connect(lambda: closed.append(1))
    d.on_top.click()
    assert seen == [True] and d.isVisible() and d.windowFlags() & Qt.WindowStaysOnTopHint
    d.on_top.click()
    assert seen == [True, False] and d.isVisible() and not d.windowFlags() & Qt.WindowStaysOnTopHint
    assert closed == []  # switching must not count as closing (that quits the app)
    d.hide()


def test_app_always_opens_in_full_view(tmp_path):
    from app.controller import AppController
    app = QApplication.instance() or QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    c = AppController(app, store, simulate=True, fake_ai=False)
    assert c.dashboard.on_top.isChecked()  # default
    c.dashboard.show()
    c.dashboard.view_btn.click()
    c.dashboard.on_top.click()
    assert c.dashboard.compact
    c._save_geometry()
    c.engine.shutdown()
    c.dashboard.hide()
    again = AppController(app, store, simulate=True, fake_ai=False)
    assert not again.dashboard.compact and again.dashboard.size() == again.dashboard.FULL_SIZE
    assert not again.dashboard.on_top.isChecked()  # this choice is kept
    again.engine.shutdown()


def test_pop_ups_open_above_the_dashboard(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from app.gui.review_dialog import ReviewDialog
    from app.gui.settings_window import SettingsDialog
    from app.gui.transcript_dialog import TranscriptDialog
    for dlg in (ReviewDialog("q", "ChatGPT"), TranscriptDialog(tmp_path / "t.txt", "text"),
                SettingsDialog(Settings(), window_lister=lambda: [])):
        assert dlg.windowFlags() & Qt.WindowStaysOnTopHint


def _caption_wait(mode, changes_every_ms=0):
    """Seconds from Ctrl+Enter until the captions are taken, with the default settings."""
    import time as _time
    from types import SimpleNamespace

    from PySide6.QtCore import QEventLoop, QObject, QTimer

    from app.config.settings import Settings
    from app.controller import AppController

    class Host(QObject):
        MAX_CAPTION_WAIT_S = AppController.MAX_CAPTION_WAIT_S

    host = Host()
    host.settings = Settings(capture_mode=mode)
    host.buffer = SimpleNamespace(last_content_change=_time.monotonic() - 5)
    host.window = SimpleNamespace(set_status=lambda *a: None)
    host.dashboard = SimpleNamespace(set_send_status=lambda *a: None)
    talk = QTimer(host)
    talk.timeout.connect(lambda: setattr(host.buffer, "last_content_change", _time.monotonic()))
    if changes_every_ms:
        talk.start(changes_every_ms)
    loop = QEventLoop()
    started = _time.monotonic()
    QTimer.singleShot(6000, loop.quit)
    AppController._after_captions_settle(host, loop.quit)
    loop.exec()
    talk.stop()
    return _time.monotonic() - started


def test_live_captions_have_shorter_waits(qapp):
    assert 1.0 <= _caption_wait("livecaptions") < 1.3
    assert 2.5 <= _caption_wait("livecaptions", changes_every_ms=100) < 2.8  # someone keeps talking
    assert 1.5 <= _caption_wait("auto") < 1.8  # Meet/Zoom: unchanged
