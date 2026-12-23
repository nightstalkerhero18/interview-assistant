"""Shows the saved whole-interview transcript with Copy / Open / New interview actions."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                               QVBoxLayout)


class TranscriptDialog(QDialog):
    new_interview_requested = Signal()

    def __init__(self, path: Path, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Interview transcript")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)  # the dashboard is on top too
        self.resize(760, 640)
        self._path = path
        lay = QVBoxLayout(self)
        info = QLabel(f"Saved to: {path}")
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info.setWordWrap(True)
        lay.addWidget(info)
        self.view = QPlainTextEdit(text)
        self.view.setReadOnly(True)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        for label, slot in (("Copy all", self._copy), ("Open file", self._open_file),
                            ("Open folder", self._open_folder)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        new = QPushButton("Start new interview")
        new.setToolTip("Clear the captured captions so the next transcript starts empty. "
                       "The saved file is kept.")
        new.clicked.connect(self._new_interview)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(new)
        row.addWidget(close)
        lay.addLayout(row)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.view.toPlainText())

    def _open_file(self) -> None:
        os.startfile(str(self._path))

    def _open_folder(self) -> None:
        os.startfile(str(self._path.parent))

    def _new_interview(self) -> None:
        if QMessageBox.question(self, "Start new interview",
                                "Clear the captured captions for the next interview?\n"
                                "The saved transcript file is kept.") == QMessageBox.Yes:
            self.new_interview_requested.emit()
            self.accept()
