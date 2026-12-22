""""Select Caption Region": drag a rectangle over a snapshot of the Meet window.

The region is stored as fractions of the Meet window, so it stays valid when
you switch to ChatGPT, move or resize Chrome, or change monitor/DPI. Capturing
it needs Meet to be on screen (not minimized); the app says so if it is not.
"""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QMessageBox

from app.config.settings import OcrRegion
from app.gui.settings_window import RegionCalibrationDialog


def select_caption_region(parent, meeting_hwnd: int, current: OcrRegion) -> OcrRegion | None:
    if not meeting_hwnd:
        QMessageBox.information(parent, "Select Caption Region", "No Google Meet window found. Open the meeting "
                                "in Chrome first.")
        return None
    from app.capture.chrome_detector import is_minimized
    from app.capture.screen_capture import capture_full_window
    if is_minimized(meeting_hwnd):
        QMessageBox.warning(parent, "Select Caption Region", "The Meet window is minimized. Screen capture "
                            "cannot see minimized windows — restore it and try again.")
        return None
    img = capture_full_window(meeting_hwnd)
    if img is None:
        QMessageBox.warning(parent, "Select Caption Region", "Could not capture the Meet window.")
        return None
    dlg = RegionCalibrationDialog(img, current, parent)
    if dlg.exec() == QDialog.Accepted and dlg.region is not None:
        return dlg.region
    return None
