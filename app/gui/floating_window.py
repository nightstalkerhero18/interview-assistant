"""Always-on-top floating answer window.

Designed not to disturb Google Meet: it never activates itself when content
updates, and by default (``no_activate``) it never takes keyboard focus even
when clicked, so typing in Meet keeps working.
"""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QMouseEvent
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizeGrip,
                               QTextBrowser, QVBoxLayout, QWidget)

from app.gui.theme import STATUS_COLORS, floating_stylesheet

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080


class _DragHeader(QFrame):
    def __init__(self, window: QWidget):
        super().__init__(window)
        self._window = window
        self._offset: QPoint | None = None

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.LeftButton:
            self._offset = e.globalPosition().toPoint() - self._window.frameGeometry().topLeft()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self._offset is not None and e.buttons() & Qt.LeftButton:
            self._window.move(e.globalPosition().toPoint() - self._offset)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        self._offset = None


class FloatingWindow(QWidget):
    regenerate_clicked = Signal()
    copy_clicked = Signal()
    pause_clicked = Signal()
    settings_clicked = Signal()
    hide_clicked = Signal()
    quit_clicked = Signal()
    answer_mode_changed = Signal(str)
    chatgpt_clicked = Signal()

    def __init__(self, theme: str = "system", font_pt: int = 12, opacity: float = 0.94,
                 no_activate: bool = True):
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        if no_activate:
            flags |= Qt.WindowDoesNotAcceptFocus
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle("Meet AI Assistant")
        self._no_activate = no_activate
        self._theme = theme
        self._font_pt = font_pt
        self._answer_md = ""
        self._dirty = False
        self._build()
        self.apply_appearance(theme, font_pt, opacity)
        # Coalesce streaming updates: re-render at most every 60 ms.
        self._render_timer = QTimer(self)
        self._render_timer.setInterval(60)
        self._render_timer.timeout.connect(self._flush_answer)
        self._render_timer.start()
        self.resize(460, 560)

    # ------------------------------------------------------------- layout
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        root = QFrame(self)
        root.setObjectName("Root")
        outer.addWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)

        header = _DragHeader(self)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 0, 0)
        self.dot = QLabel("●")
        self.dot.setToolTip("Caption reception indicator")
        title = QLabel("MEETING AI ASSISTANT")
        title.setObjectName("Title")
        self.method_label = QLabel("–")
        self.method_label.setObjectName("Method")
        self.method_label.setToolTip("Current capture method")
        hide_btn = QPushButton("–")
        hide_btn.setObjectName("Icon")
        hide_btn.setToolTip("Hide (Ctrl+Shift+H to show again)")
        hide_btn.clicked.connect(self.hide_clicked)
        quit_btn = QPushButton("×")
        quit_btn.setObjectName("Icon")
        quit_btn.setToolTip("Quit")
        quit_btn.clicked.connect(self.quit_clicked)
        hl.addWidget(self.dot)
        hl.addWidget(title)
        hl.addStretch(1)
        hl.addWidget(self.method_label)
        hl.addWidget(hide_btn)
        hl.addWidget(quit_btn)
        lay.addWidget(header)

        self.status_label = QLabel("Status: starting…")
        self.status_label.setObjectName("Status")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        ql = QLabel("Latest captured question")
        ql.setObjectName("SectionLabel")
        lay.addWidget(ql)
        self.question_label = QLabel("Press Ctrl+Enter after the interviewer asks a question.")
        self.question_label.setObjectName("Question")
        self.question_label.setWordWrap(True)
        self.question_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.question_label.setMaximumHeight(110)
        lay.addWidget(self.question_label)

        al = QLabel("AI answer")
        al.setObjectName("SectionLabel")
        lay.addWidget(al)
        self.answer_view = QTextBrowser()
        self.answer_view.setOpenExternalLinks(False)
        self.answer_view.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.answer_view, 1)

        actions = QHBoxLayout()
        self.regen_btn = QPushButton("Regenerate")
        self.copy_btn = QPushButton("Copy")
        self.pause_btn = QPushButton("Pause")
        self.settings_btn = QPushButton("Settings")
        self.chatgpt_btn = QPushButton("→ ChatGPT")
        self.chatgpt_btn.setToolTip("Paste the latest question into the ChatGPT window (Ctrl+Shift+Enter)")
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Short", "Standard", "Detailed"])
        self.mode_combo.setToolTip("Answer length")
        for b in (self.regen_btn, self.copy_btn, self.pause_btn, self.settings_btn, self.chatgpt_btn,
                  self.mode_combo):
            b.setFocusPolicy(Qt.NoFocus)
        self.regen_btn.clicked.connect(self.regenerate_clicked)
        self.copy_btn.clicked.connect(self.copy_clicked)
        self.pause_btn.clicked.connect(self.pause_clicked)
        self.settings_btn.clicked.connect(self.settings_clicked)
        self.chatgpt_btn.clicked.connect(self.chatgpt_clicked)
        self.mode_combo.currentTextChanged.connect(lambda t: self.answer_mode_changed.emit(t.lower()))
        for w in (self.regen_btn, self.copy_btn, self.pause_btn, self.chatgpt_btn, self.settings_btn):
            actions.addWidget(w)
        actions.addStretch(1)
        actions.addWidget(self.mode_combo)
        lay.addLayout(actions)

        footer = QHBoxLayout()
        self.metrics_label = QLabel("")
        self.metrics_label.setObjectName("Metrics")
        self.metrics_label.setWordWrap(True)
        footer.addWidget(self.metrics_label, 1)
        footer.addWidget(QSizeGrip(self), 0, Qt.AlignBottom | Qt.AlignRight)
        lay.addLayout(footer)

    # -------------------------------------------------------- appearance
    def apply_appearance(self, theme: str, font_pt: int, opacity: float) -> None:
        self._theme, self._font_pt = theme, font_pt
        self.setStyleSheet(floating_stylesheet(theme, font_pt))
        f = QFont(self.answer_view.font())
        f.setPointSize(font_pt)
        self.answer_view.setFont(f)
        self.setWindowOpacity(opacity)
        self._dirty = True

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        self.quit_clicked.emit()  # Alt+F4 quits, like the × button

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._no_activate and sys.platform == "win32":
            # WS_EX_NOACTIVATE: clicks work but the window never takes focus from Meet.
            try:
                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
                style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            except Exception:
                pass

    def set_answer_mode(self, mode: str) -> None:
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentText(mode.capitalize())
        self.mode_combo.blockSignals(False)

    # ------------------------------------------------------------ status
    def set_status(self, state: str, text: str) -> None:
        self.status_label.setText(f"Status: {text}")
        self.status_label.setToolTip(text)

    def set_capture_indicator(self, state: str, method: str, receiving: bool) -> None:
        color = STATUS_COLORS["receiving"] if receiving else STATUS_COLORS.get(state, "#9aa0a6")
        self.dot.setStyleSheet(f"color:{color}; font-size:12pt;")
        self.dot.setToolTip("Captions are being received" if receiving else "No caption text received recently")
        self.method_label.setText(method)

    def set_paused(self, paused: bool) -> None:
        self.pause_btn.setText("Resume" if paused else "Pause")

    def set_metrics(self, text: str) -> None:
        self.metrics_label.setText(text)

    # ------------------------------------------------------------ content
    def set_question(self, text: str) -> None:
        self.question_label.setText(text)

    def clear_answer(self, placeholder: str = "") -> None:
        self._answer_md = placeholder
        self._dirty = True
        self._flush_answer()

    def append_answer(self, delta: str) -> None:
        self._answer_md += delta
        self._dirty = True

    def set_answer(self, text: str) -> None:
        self._answer_md = text
        self._dirty = True
        self._flush_answer()

    def show_error(self, message: str) -> None:
        self._answer_md = f"**Error**\n\n{message}"
        self._dirty = True
        self._flush_answer()

    def answer_text(self) -> str:
        return self._answer_md

    def _flush_answer(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        bar = self.answer_view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        pos = bar.value()
        self.answer_view.setMarkdown(self._answer_md)
        # Keep the reader's position: stay at the top while streaming unless they scrolled down.
        bar.setValue(bar.maximum() if (at_bottom and pos > 0) else pos)
