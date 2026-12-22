"""Optional preview of the extracted question before it is sent (manual review)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout


class ReviewDialog(QDialog):
    def __init__(self, question: str, destination: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Send this question?")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.resize(520, 220)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Extracted question → {destination}. Edit it if needed:"))
        self.edit = QPlainTextEdit(question)
        lay.addWidget(self.edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Send")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def question(self) -> str:
        return self.edit.toPlainText().strip()
