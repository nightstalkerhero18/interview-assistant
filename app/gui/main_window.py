"""Compact dashboard: status, selected windows, latest caption/question, send status, toggles."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from app.gui.theme import STATUS_COLORS


def _value_label() -> QLabel:
    lbl = QLabel("–")
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lbl


class DashboardWindow(QWidget):
    select_region_clicked = Signal()
    live_captions_clicked = Signal()
    end_interview_clicked = Signal()
    refresh_chatgpt_clicked = Signal()
    chatgpt_window_chosen = Signal(int)
    bind_conversation_clicked = Signal()
    auto_submit_toggled = Signal(bool)
    review_toggled = Signal(bool)
    send_setup_clicked = Signal()
    settings_clicked = Signal()
    toggle_answer_window_clicked = Signal()
    send_now_clicked = Signal()
    pause_clicked = Signal()
    closed = Signal()  # X button or Alt+F4

    def __init__(self):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Meet Interview Assistant — Dashboard")
        self.resize(560, 620)
        lay = QVBoxLayout(self)

        meet = QGroupBox("Captions")
        f = QFormLayout(meet)
        self.meeting_label = _value_label()
        self.capture_label = _value_label()
        self.caption_dot = QLabel("●")
        cap_row = QHBoxLayout()
        cap_row.addWidget(self.caption_dot)
        cap_row.addWidget(self.capture_label, 1)
        cap_w = QWidget()
        cap_w.setLayout(cap_row)
        cap_row.setContentsMargins(0, 0, 0, 0)
        self.ocr_label = _value_label()
        self.region_btn = QPushButton("Select Caption Region")
        self.region_btn.setToolTip("Drag a rectangle around Meet's caption area (used by the OCR fallback).")
        self.region_btn.clicked.connect(self.select_region_clicked)
        f.addRow("Meeting window", self.meeting_label)
        f.addRow("Caption capture", cap_w)
        f.addRow("OCR", self.ocr_label)
        f.addRow("", self.region_btn)
        self.live_btn = QPushButton("Start / use Windows Live Captions")
        self.live_btn.setToolTip("Open Windows Live Captions (Win + Ctrl + L) and read captions from it instead of "
                                 "the Meet page. Works with any meeting app; no speaker names.")
        self.live_btn.clicked.connect(self.live_captions_clicked)
        f.addRow("", self.live_btn)
        lay.addWidget(meet)

        gpt = QGroupBox("ChatGPT")
        g = QFormLayout(gpt)
        row = QHBoxLayout()
        self.chatgpt_combo = QComboBox()
        self.chatgpt_combo.activated.connect(lambda i: self.chatgpt_window_chosen.emit(
            int(self.chatgpt_combo.itemData(i) or 0)))
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_chatgpt_clicked)
        row.addWidget(self.chatgpt_combo, 1)
        row.addWidget(refresh)
        row.setContentsMargins(0, 0, 0, 0)
        row_w = QWidget()
        row_w.setLayout(row)
        self.conversation_label = _value_label()
        bind = QPushButton("Use the conversation open now")
        bind.setToolTip("Bind this session to the conversation currently open in the selected window.")
        bind.clicked.connect(self.bind_conversation_clicked)
        self.auto_submit = QCheckBox("Auto-submit (press Enter in ChatGPT automatically)")
        self.auto_submit.toggled.connect(self.auto_submit_toggled)
        self.review = QCheckBox("Preview and edit the question before sending")
        self.review.toggled.connect(self.review_toggled)
        setup = QPushButton("Send interview setup to ChatGPT")
        setup.clicked.connect(self.send_setup_clicked)
        g.addRow("Window", row_w)
        g.addRow("Conversation", self.conversation_label)
        g.addRow("", bind)
        g.addRow("", self.auto_submit)
        g.addRow("", self.review)
        g.addRow("", setup)
        lay.addWidget(gpt)

        last = QGroupBox("Latest")
        h = QFormLayout(last)
        self.caption_label = _value_label()
        self.question_label = _value_label()
        self.send_label = _value_label()
        self.error_label = _value_label()
        self.error_label.setStyleSheet(f"color:{STATUS_COLORS['error']};")
        self.metrics_label = _value_label()
        h.addRow("Recognized caption", self.caption_label)
        h.addRow("Extracted question", self.question_label)
        h.addRow("Send status", self.send_label)
        h.addRow("Error", self.error_label)
        h.addRow("Timings", self.metrics_label)
        lay.addWidget(last, 1)

        actions = QHBoxLayout()
        send = QPushButton("Send captions to ChatGPT now (Ctrl+Enter)")
        send.clicked.connect(self.send_now_clicked)
        self.pause_btn = QPushButton("Pause capture")
        self.pause_btn.clicked.connect(self.pause_clicked)
        actions.addWidget(send, 1)
        actions.addWidget(self.pause_btn)
        lay.addLayout(actions)

        end = QPushButton("End interview — save whole transcript")
        end.setToolTip("Save every caption of this interview (with times and speakers) to "
                       "Documents\\MeetAIAssistant\\transcripts and show it. Stays on this PC.")
        end.clicked.connect(self.end_interview_clicked)
        lay.addWidget(end)

        buttons = QHBoxLayout()
        # Only used when answers come from the OpenAI API; with ChatGPT the answer is in ChatGPT.
        self.answer_btn = QPushButton("Show / hide AI answer window")
        self.answer_btn.clicked.connect(self.toggle_answer_window_clicked)
        settings = QPushButton("Settings…")
        settings.clicked.connect(self.settings_clicked)
        buttons.addWidget(self.answer_btn)
        buttons.addStretch(1)
        buttons.addWidget(settings)
        lay.addLayout(buttons)

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        self.closed.emit()

    # ------------------------------------------------------------- updates
    def set_toggles(self, auto_submit: bool, review: bool) -> None:
        for box, value in ((self.auto_submit, auto_submit), (self.review, review)):
            box.blockSignals(True)
            box.setChecked(value)
            box.blockSignals(False)

    def set_capture(self, state: str, method: str, message: str, receiving: bool, window_title: str) -> None:
        color = STATUS_COLORS["receiving"] if receiving else STATUS_COLORS.get(state, "#9aa0a6")
        self.caption_dot.setStyleSheet(f"color:{color};")
        self.capture_label.setText(f"{method}: {message}" if message else method)
        self.meeting_label.setText(window_title or "not found")

    def set_ocr_info(self, text: str) -> None:
        self.ocr_label.setText(text)

    def set_chatgpt_windows(self, windows, selected_hwnd: int) -> None:
        self.chatgpt_combo.clear()
        self.chatgpt_combo.addItem("Auto-detect ChatGPT window", 0)
        for w in windows:
            self.chatgpt_combo.addItem(w.label, w.hwnd)
        self.chatgpt_combo.setCurrentIndex(max(0, self.chatgpt_combo.findData(selected_hwnd)))

    def set_conversation(self, text: str) -> None:
        self.conversation_label.setText(text)

    def set_caption(self, text: str) -> None:
        self.caption_label.setText(text[-220:] if text else "–")

    def set_question(self, text: str) -> None:
        self.question_label.setText(text or "–")

    def set_send_status(self, text: str) -> None:
        self.send_label.setText(text)

    def set_error(self, text: str) -> None:
        self.error_label.setText(text or "")

    def set_paused(self, paused: bool) -> None:
        self.pause_btn.setText("Resume capture" if paused else "Pause capture")

    def set_answer_window_available(self, available: bool) -> None:
        self.answer_btn.setVisible(available)

    def set_metrics(self, text: str) -> None:
        self.metrics_label.setText(text)
