"""Compact dashboard: status, selected windows, latest caption/question, send status, toggles."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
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
    on_top_toggled = Signal(bool)

    FULL_SIZE = QSize(560, 620)
    COMPACT_SIZE = QSize(460, 330)

    def __init__(self):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Meet Interview Assistant — Dashboard")
        self.resize(self.FULL_SIZE)
        self.compact = False
        self._sizes = {False: self.FULL_SIZE, True: self.COMPACT_SIZE}  # last size of each view
        self._caption = self._sent = ""
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        # The compact view hides the Captions group, so its status is repeated here.
        self.status_dot = QLabel("●")
        self.status_label = QLabel("Starting…")
        self.on_top = QCheckBox("Keep on top")
        self.on_top.toggled.connect(self._on_top_clicked)
        self.view_btn = QPushButton("Compact view")
        self.view_btn.setToolTip("Show only what you need while the interview is running.")
        self.view_btn.clicked.connect(lambda: self.set_compact(not self.compact))
        top.addWidget(self.status_dot)
        top.addWidget(self.status_label)
        top.addStretch(1)
        top.addWidget(self.on_top)
        top.addWidget(self.view_btn)
        lay.addLayout(top)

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
        h = self._latest_form = QFormLayout(last)
        self.caption_label = _value_label()
        self.question_label = _value_label()
        for lbl in (self.caption_label, self.question_label):
            lbl.setMinimumHeight(2 * lbl.fontMetrics().lineSpacing())  # else the last line is cut off
        self.send_label = _value_label()
        self.error_label = _value_label()
        self.error_label.setStyleSheet(f"color:{STATUS_COLORS['error']};")
        self.metrics_label = _value_label()
        h.addRow("Recognized caption", self.caption_label)
        h.addRow("Last text sent", self.question_label)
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

        self._bottom_row = QWidget()
        buttons = QHBoxLayout(self._bottom_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        # Only used when answers come from the OpenAI API; with ChatGPT the answer is in ChatGPT.
        self.answer_btn = QPushButton("Show / hide AI answer window")
        self.answer_btn.clicked.connect(self.toggle_answer_window_clicked)
        settings = QPushButton("Settings…")
        settings.clicked.connect(self.settings_clicked)
        buttons.addWidget(self.answer_btn)
        buttons.addStretch(1)
        buttons.addWidget(settings)
        lay.addWidget(self._bottom_row)
        self._full_only = (meet, gpt, self._bottom_row)

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        self.closed.emit()

    # ---------------------------------------------------------- view, on top
    def _on_top_clicked(self, on: bool) -> None:
        self.set_on_top(on)
        self.on_top_toggled.emit(on)

    def set_on_top(self, on: bool) -> None:
        """Stay above other windows. Minimizing still works and is kept."""
        self.on_top.blockSignals(True)
        self.on_top.setChecked(on)
        self.on_top.blockSignals(False)
        if bool(self.windowFlags() & Qt.WindowStaysOnTopHint) == on:
            return
        visible, state = self.isVisible(), self.windowState()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)  # Qt hides the window to apply this
        if visible:
            self.setWindowState(state)
            self.show()

    def set_compact(self, compact: bool) -> None:
        """Compact: only the status line, the "Latest" part, the send/pause buttons and End interview.

        Not remembered: the app always opens in the full view, to set up the next interview.
        """
        if compact == self.compact:
            return
        if self.isMaximized():
            self.showNormal()
        self._sizes[self.compact] = self.size()
        self.compact = compact
        for w in self._full_only:
            w.setVisible(not compact)
        self._latest_form.setRowVisible(self.metrics_label, not compact)
        self.view_btn.setText("Full view" if compact else "Compact view")
        self.layout().activate()  # lets the window become smaller now
        self.resize(self._sizes[compact])
        self._keep_on_screen()

    def _keep_on_screen(self) -> None:
        """Move the window up/left if growing pushed it over the edge of the screen."""
        frame = self.frameGeometry()
        screen = QGuiApplication.screenAt(frame.topLeft()) or self.screen()
        area = screen.availableGeometry()
        x = max(area.left(), min(frame.left(), area.right() - frame.width() + 1))
        y = max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1))
        if (x, y) != (frame.left(), frame.top()):
            self.move(x, y)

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
        self.status_dot.setStyleSheet(f"color:{color};")
        short = {"receiving": "Receiving captions", "monitoring": "Connected, waiting for speech",
                 "searching": "No captions yet", "paused": "Paused", "error": "Caption error",
                 "stopped": "Stopped"}
        self.status_label.setText(short.get("receiving" if receiving and state != "paused" else
                                            "monitoring" if state == "receiving" else state, state))
        self.status_label.setToolTip(message)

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
        self._caption = text or ""
        self._show_texts()

    def set_question(self, text: str) -> None:
        self._sent = text or ""
        self._show_texts()

    def _show_texts(self) -> None:
        """The end of each text (the newest words), short enough to be fully visible in both views."""
        for label, text in ((self.caption_label, self._caption), (self.question_label, self._sent)):
            text = text.replace("\n", " ")
            label.setText((text if len(text) <= 110 else "…" + text[-110:].lstrip()) or "–")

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
