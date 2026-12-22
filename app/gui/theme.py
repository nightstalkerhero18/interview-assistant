"""Light/dark styling for the floating window and dialogs."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

DARK = {
    "bg": "#1f2125", "panel": "#2a2d33", "text": "#e8eaed", "muted": "#9aa0a6",
    "accent": "#8ab4f8", "border": "#3c4043", "button": "#33363c", "button_hover": "#3e424a",
}
LIGHT = {
    "bg": "#f8f9fa", "panel": "#ffffff", "text": "#202124", "muted": "#5f6368",
    "accent": "#1a73e8", "border": "#dadce0", "button": "#eef0f2", "button_hover": "#e2e5e8",
}
STATUS_COLORS = {
    "receiving": "#34a853", "monitoring": "#fbbc04", "searching": "#fbbc04",
    "paused": "#9aa0a6", "error": "#ea4335", "stopped": "#9aa0a6", "generating": "#8ab4f8",
}


def resolve_dark(theme: str) -> bool:
    if theme == "dark":
        return True
    if theme == "light":
        return False
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return True


def palette(theme: str) -> dict[str, str]:
    return DARK if resolve_dark(theme) else LIGHT


def floating_stylesheet(theme: str, font_pt: int) -> str:
    c = palette(theme)
    return f"""
    #Root {{ background:{c['bg']}; border:1px solid {c['border']}; border-radius:10px; }}
    QLabel {{ color:{c['text']}; font-size:{font_pt}pt; }}
    #Title {{ color:{c['muted']}; font-size:{max(8, font_pt - 3)}pt; font-weight:600; letter-spacing:1px; }}
    #Status, #Method, #Metrics, #SectionLabel {{ color:{c['muted']}; font-size:{max(8, font_pt - 3)}pt; }}
    #Method {{ border:1px solid {c['border']}; border-radius:8px; padding:1px 6px; }}
    #Question {{ background:{c['panel']}; border:1px solid {c['border']}; border-radius:6px; padding:6px;
                 font-size:{max(8, font_pt - 1)}pt; }}
    QTextBrowser {{ background:{c['panel']}; color:{c['text']}; border:1px solid {c['border']};
                   border-radius:6px; padding:6px; font-size:{font_pt}pt; }}
    QPushButton, QComboBox {{ background:{c['button']}; color:{c['text']}; border:1px solid {c['border']};
                   border-radius:6px; padding:3px 9px; font-size:{max(8, font_pt - 2)}pt; }}
    QPushButton:hover {{ background:{c['button_hover']}; }}
    QPushButton#Icon {{ padding:0px 6px; border:none; background:transparent; font-size:{font_pt}pt; }}
    QComboBox QAbstractItemView {{ background:{c['panel']}; color:{c['text']}; }}
    QScrollBar:vertical {{ background:transparent; width:8px; }}
    QScrollBar::handle:vertical {{ background:{c['border']}; border-radius:4px; min-height:24px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}
    """
