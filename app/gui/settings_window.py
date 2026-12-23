"""Settings dialog (normal focusable window) and OCR region calibration.

Only the options that matter for the ChatGPT workflow are shown. Everything else (OpenAI API mode,
timing and parser tuning, floating-window appearance) keeps its value in settings.json.
"""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                               QRubberBand, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from app.config.settings import OcrRegion, Settings

CAPTURE_LABELS = {
    "auto": "Google Meet captions in Chrome (recommended)",
    "livecaptions": "Windows Live Captions (any meeting app, no speaker names)",
    "ocr": "Screen OCR of the selected caption region",
    "accessibility": "Google Meet captions in Chrome, no OCR fallback",
}


def _file_row(parent: QWidget, edit: QLineEdit, caption: str) -> QWidget:
    w = QWidget(parent)
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    btn = QPushButton("Browse…")

    def pick():
        path, _ = QFileDialog.getOpenFileName(parent, caption, str(Path.home()),
                                              "Documents (*.txt *.md *.pdf *.docx);;All files (*)")
        if path:
            edit.setText(path)
    btn.clicked.connect(pick)
    h.addWidget(edit, 1)
    h.addWidget(btn)
    return w


def _note(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet("color: gray;")
    return lbl


class SettingsDialog(QDialog):
    prime_chatgpt_requested = Signal()

    def __init__(self, settings: Settings, parent=None, window_lister=None, current_hwnd: int = 0,
                 chatgpt_lister=None):
        super().__init__(parent)
        self.setWindowTitle("Meet AI Assistant — Settings")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.resize(600, 520)
        self.s = copy.deepcopy(settings)
        self._window_lister = window_lister
        self._chatgpt_lister = chatgpt_lister
        self._current_hwnd = current_hwnd
        self.api_key_changed = False  # the API key is no longer edited here

        tabs = QTabWidget(self)
        tabs.addTab(self._tab_captions(), "Captions")
        tabs.addTab(self._tab_chatgpt(), "ChatGPT")
        tabs.addTab(self._tab_interview(), "Interview info")
        tabs.addTab(self._tab_other(), "Hotkeys && files")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(buttons)

    # ---------------------------------------------------------------- tabs
    def _tab_captions(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.capture_mode = QComboBox()
        for key, label in CAPTURE_LABELS.items():
            self.capture_mode.addItem(label, key)
        self.capture_mode.setCurrentIndex(max(0, self.capture_mode.findData(self.s.capture_mode)))
        f.addRow("Caption source", self.capture_mode)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self.window_combo = QComboBox()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._refresh_windows)
        h.addWidget(self.window_combo, 1)
        h.addWidget(refresh)
        f.addRow("Meeting window", row)
        self._refresh_windows()
        self.send_what = QComboBox()
        self.send_what.addItem("Everything new since the last send (recommended)", "new_captions")
        self.send_what.addItem("Only the last caption lines", "screen_lines")
        self.send_what.setCurrentIndex(max(0, self.send_what.findData(self.s.send_mode)))
        f.addRow("Ctrl+Enter sends", self.send_what)
        self.line_count = QSpinBox()
        self.line_count.setRange(1, 10)
        self.line_count.setSuffix(" lines")
        self.line_count.setValue(self.s.screen_line_count)
        self.line_count.setToolTip("Ctrl+Enter sends this many caption lines, counted from the bottom of "
                                   "the captions as shown on screen.")
        self.line_count.setEnabled(self.send_what.currentData() == "screen_lines")
        self.send_what.currentIndexChanged.connect(
            lambda _i: self.line_count.setEnabled(self.send_what.currentData() == "screen_lines"))
        f.addRow("Number of lines", self.line_count)
        self.ocr_lang = QLineEdit(self.s.ocr_language)
        self.ocr_lang.setToolTip("Only for Screen OCR, e.g. en-US or en-GB. The caption region is set "
                                 "with 'Select Caption Region' in the dashboard.")
        f.addRow("OCR language", self.ocr_lang)
        f.addRow(_note("Meet captions: turn on captions (CC) in Meet. Windows Live Captions: Win + Ctrl + L, "
                       "language in its ⚙ menu."))
        return w

    def _refresh_windows(self) -> None:
        self.window_combo.clear()
        self.window_combo.addItem("Auto-detect Meet / Zoom window", 0)
        wins = self._window_lister() if self._window_lister else []
        for win in wins:
            self.window_combo.addItem(win.label, win.hwnd)
        idx = self.window_combo.findData(self.s.window_hwnd)
        self.window_combo.setCurrentIndex(max(idx, 0))

    def _tab_chatgpt(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self.chatgpt_combo = QComboBox()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._refresh_chatgpt)
        h.addWidget(self.chatgpt_combo, 1)
        h.addWidget(refresh)
        f.addRow("ChatGPT window", row)
        self._refresh_chatgpt()
        self.auto_send = QCheckBox("Press Enter automatically after pasting")
        self.auto_send.setChecked(self.s.chatgpt_auto_send)
        f.addRow("", self.auto_send)
        self.restore_focus = QCheckBox("Then switch back to the meeting window")
        self.restore_focus.setChecked(self.s.chatgpt_restore_focus)
        f.addRow("", self.restore_focus)
        self.keep_on_top = QCheckBox("Keep the ChatGPT window on top")
        self.keep_on_top.setChecked(self.s.chatgpt_keep_on_top)
        f.addRow("", self.keep_on_top)
        self.confirm_conv = QCheckBox("Confirm the ChatGPT conversation on the first send")
        self.confirm_conv.setChecked(self.s.confirm_conversation)
        f.addRow("", self.confirm_conv)
        self.review = QCheckBox("Preview and edit the text before sending")
        self.review.setChecked(self.s.review_before_send)
        f.addRow("", self.review)
        f.addRow(_note("Use the ChatGPT desktop app, or chatgpt.com in its own Chrome window. Answers stay "
                       "in ChatGPT; the app does not read ChatGPT's replies."))
        return w

    def _refresh_chatgpt(self) -> None:
        self.chatgpt_combo.clear()
        self.chatgpt_combo.addItem("Auto-detect ChatGPT window", 0)
        for win in (self._chatgpt_lister() if self._chatgpt_lister else []):
            self.chatgpt_combo.addItem(win.label, win.hwnd)
        self.chatgpt_combo.setCurrentIndex(max(0, self.chatgpt_combo.findData(self.s.chatgpt_hwnd)))

    def _tab_interview(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        self.resume = QLineEdit(self.s.resume_file)
        f.addRow("Resume file", _file_row(w, self.resume, "Select resume"))
        self.jd = QLineEdit(self.s.job_description_file)
        f.addRow("Job description file", _file_row(w, self.jd, "Select job description"))
        self.jd_text = QPlainTextEdit(self.s.job_description_text)
        self.jd_text.setPlaceholderText("Or paste the job description here. Pasted text is used instead of "
                                        "the file above.")
        self.jd_text.setMaximumHeight(110)
        f.addRow("Job description (paste text)", self.jd_text)
        self.company = QLineEdit(self.s.company_name)
        f.addRow("Company", self.company)
        self.stack = QLineEdit(self.s.tech_stack)
        self.stack.setPlaceholderText("e.g. React, TypeScript, Node.js, AWS Lambda, PostgreSQL")
        f.addRow("Required tech stack", self.stack)
        self.answer_style = QPlainTextEdit(self.s.answer_style)
        self.answer_style.setMaximumHeight(130)
        f.addRow("Answer style", self.answer_style)
        prime = QPushButton("Send interview setup to ChatGPT")
        prime.setToolTip("Pastes the answer style, resume and job description into the ChatGPT chat once. "
                         "Uses the saved settings — click Save first if you changed this tab.")
        prime.clicked.connect(self.prime_chatgpt_requested)
        f.addRow(prime)
        f.addRow(_note("Sent to ChatGPT only when you click 'Send interview setup to ChatGPT', "
                       "once at the start of a new chat."))
        return w

    def _tab_other(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        hk = self.s.hotkeys
        self.hk_ask = QLineEdit(hk.ask)
        self.hk_pause = QLineEdit(hk.pause)
        self.hk_toggle = QLineEdit(hk.toggle_window)
        f.addRow("Send captions to ChatGPT", self.hk_ask)
        f.addRow("Pause / resume capture", self.hk_pause)
        f.addRow("Show dashboard", self.hk_toggle)
        f.addRow(_note("Format: ctrl+enter, ctrl+shift+p, alt+f9."))
        from app.utils.caption_log import default_captions_folder
        self.save_captions = QCheckBox("Save each Ctrl+Enter (the text sent) to a daily text file")
        self.save_captions.setChecked(self.s.save_captions)
        f.addRow(self.save_captions)
        self.captions_folder = QLineEdit(self.s.captions_folder)
        self.captions_folder.setPlaceholderText(str(default_captions_folder()))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._pick_captions_folder)
        open_btn = QPushButton("Open folder")
        open_btn.clicked.connect(self._open_captions_folder)
        h.addWidget(self.captions_folder, 1)
        h.addWidget(browse)
        h.addWidget(open_btn)
        f.addRow("Caption files folder", row)
        f.addRow(_note("The whole interview transcript is saved with 'End interview' in the dashboard."))
        return w

    def _pick_captions_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Folder for caption files",
                                                self.captions_folder.text() or str(Path.home()))
        if path:
            self.captions_folder.setText(path)

    def _open_captions_folder(self) -> None:
        import os
        from app.utils.caption_log import default_captions_folder
        folder = Path(self.captions_folder.text().strip() or default_captions_folder())
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))

    # ----------------------------------------------------------------- save
    def _save(self) -> None:
        from app.hotkeys.global_hotkeys import HotkeyParseError, parse_hotkey
        s = self.s
        hotkeys = {"Send captions to ChatGPT": ("ask", self.hk_ask), "Pause / resume": ("pause", self.hk_pause),
                   "Show dashboard": ("toggle_window", self.hk_toggle)}
        for label, (name, edit) in hotkeys.items():
            try:
                parse_hotkey(edit.text())
            except HotkeyParseError as exc:
                QMessageBox.warning(self, "Invalid hotkey", f"{label}: {exc}")
                return
            setattr(s.hotkeys, name, edit.text().strip().lower())
        s.capture_mode = self.capture_mode.currentData()
        s.window_hwnd = int(self.window_combo.currentData() or 0)
        s.send_mode = self.send_what.currentData()
        s.screen_line_count = self.line_count.value()
        s.ocr_language = self.ocr_lang.text().strip() or "en-US"
        s.chatgpt_hwnd = int(self.chatgpt_combo.currentData() or 0)
        s.chatgpt_auto_send = self.auto_send.isChecked()
        s.chatgpt_restore_focus = self.restore_focus.isChecked()
        s.chatgpt_keep_on_top = self.keep_on_top.isChecked()
        s.confirm_conversation = self.confirm_conv.isChecked()
        s.review_before_send = self.review.isChecked()
        s.resume_file = self.resume.text().strip()
        s.job_description_file = self.jd.text().strip()
        s.job_description_text = self.jd_text.toPlainText().strip()
        s.company_name = self.company.text().strip()
        s.tech_stack = self.stack.text().strip()
        s.answer_style = self.answer_style.toPlainText().strip()
        s.save_captions = self.save_captions.isChecked()
        s.captions_folder = self.captions_folder.text().strip()
        # The job description file is not needed (or checked) when the text was pasted.
        for path in (s.resume_file, "" if s.job_description_text else s.job_description_file):
            if path and not Path(path).is_file():
                QMessageBox.warning(self, "File not found", f"Cannot find:\n{path}")
                return
        self.s.validate()
        self.accept()


class _RegionLabel(QLabel):
    def __init__(self, pixmap: QPixmap, parent=None):
        super().__init__(parent)
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())
        self._band = QRubberBand(QRubberBand.Rectangle, self)
        self._origin: QPoint | None = None
        self.selection: QRect | None = None

    def show_rect(self, rect: QRect) -> None:
        self.selection = rect
        self._band.setGeometry(rect)
        self._band.show()

    def mousePressEvent(self, e) -> None:
        self._origin = e.position().toPoint()
        self._band.setGeometry(QRect(self._origin, QSize()))
        self._band.show()

    def mouseMoveEvent(self, e) -> None:
        if self._origin is not None:
            self._band.setGeometry(QRect(self._origin, e.position().toPoint()).normalized())

    def mouseReleaseEvent(self, e) -> None:
        if self._origin is not None:
            self.selection = QRect(self._origin, e.position().toPoint()).normalized()
            self._origin = None


class RegionCalibrationDialog(QDialog):
    """Drag a rectangle over a snapshot of the Meet window to mark the caption area."""

    def __init__(self, pil_image, current: OcrRegion, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Calibrate caption region — drag over the caption area")
        self.region: OcrRegion | None = None
        img = pil_image.convert("RGB")
        qimg = QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
        self._full_size = (img.width, img.height)
        pix = QPixmap.fromImage(qimg).scaled(1000, 640, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._label = _RegionLabel(pix, self)
        self._label.show_rect(QRect(int(current.left * pix.width()), int(current.top * pix.height()),
                                    int(current.width * pix.width()), int(current.height * pix.height())))
        hint = QLabel("Turn captions on in Meet, then drag a box around the area where captions appear "
                      "(include speaker names). Keep it tight to avoid OCR of other text.")
        hint.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(hint)
        lay.addWidget(self._label)
        lay.addWidget(buttons)

    def _ok(self) -> None:
        sel = self._label.selection
        pw, ph = self._label.width(), self._label.height()
        if sel is None or sel.width() < 10 or sel.height() < 10:
            QMessageBox.information(self, "Calibrate", "Drag a rectangle around the caption area first.")
            return
        self.region = OcrRegion(sel.x() / pw, sel.y() / ph, sel.width() / pw, sel.height() / ph,
                                calibrated=True).clamp()
        self.accept()
