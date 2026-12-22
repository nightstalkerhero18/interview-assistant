"""Application settings: JSON preferences + .env + Windows Credential Manager.

Non-sensitive preferences live in ``%APPDATA%\\MeetAIAssistant\\settings.json``.
The OpenAI API key is stored in Windows Credential Manager (via ``keyring``)
or read from the ``OPENAI_API_KEY`` environment variable / ``.env`` file.
It is never written to settings.json or to logs.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

APP_NAME = "MeetAIAssistant"
KEYRING_SERVICE = "MeetAIAssistant.OpenAI"
KEYRING_USER = "api_key"

ANSWER_MODES = ("short", "standard", "detailed")
CAPTURE_MODES = ("auto", "accessibility", "ocr", "livecaptions")
THEMES = ("system", "light", "dark")
ANSWER_TARGETS = ("api", "chatgpt", "both")
SEND_MODES = ("screen_lines", "last_sentences", "page_captions", "recent_captions", "latest_question", "paragraphs")
SETTINGS_VERSION = 8

DEFAULT_ANSWER_STYLE = """- Answer in natural, spoken American English: professional but friendly.
- Start with the direct answer, then short, clear sentences.
- Short: 3–5 sentences, about 20–30 seconds when spoken aloud.
- Talk about my actual software engineering experience; use specific technical terms when needed.
- Avoid clichés and exaggerated claims. Never invent experience I do not have.
- Answer only the latest question.
- If the interviewer is explaining something rather than asking, reply with a brief acknowledgment."""

# Earlier (Japanese-interview) defaults. A saved answer style equal to one of them was never
# edited by the user, so it is replaced with DEFAULT_ANSWER_STYLE on load.
_JA_ANSWER_STYLE_V7 = """- Answer in natural, spoken Japanese: professional but friendly.
- Put the key terms first, then short, clear sentences.
- Short: 3–5 sentences, about 20–30 seconds when spoken aloud.
- Talk about my actual software engineering experience; use specific technical terms when needed.
- Avoid clichés and exaggerated claims. Never invent experience I do not have.
- Answer only the latest question.
- If the interviewer is explaining something rather than asking, reply with a brief acknowledgment."""
_JA_ANSWER_STYLE_V6 = _JA_ANSWER_STYLE_V7.replace(
    "- Short: 3–5 sentences, about 20–30 seconds when spoken aloud.", "- Usually 30–60 seconds when spoken aloud.")
_LEGACY_ANSWER_STYLES = (_JA_ANSWER_STYLE_V7, _JA_ANSWER_STYLE_V6)


def app_home() -> Path:
    """Directory for settings, logs and diagnostics."""
    override = os.environ.get("MEET_ASSISTANT_HOME")
    if override:
        base = Path(override)
    else:
        base = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass
class HotkeySettings:
    ask: str = "ctrl+enter"
    regenerate: str = "ctrl+shift+r"
    copy: str = "ctrl+shift+c"
    toggle_window: str = "ctrl+shift+h"
    pause: str = "ctrl+shift+p"
    send_chatgpt: str = "ctrl+shift+enter"


@dataclass
class OcrRegion:
    """Caption region as fractions (0..1) of the Chrome window rectangle.

    Storing fractions keeps the region correct when the window is moved,
    resized, moved to another monitor or when display scaling changes.
    """
    left: float = 0.05
    top: float = 0.58
    width: float = 0.75
    height: float = 0.30
    calibrated: bool = False

    def clamp(self) -> "OcrRegion":
        self.left = min(max(self.left, 0.0), 0.99)
        self.top = min(max(self.top, 0.0), 0.99)
        self.width = min(max(self.width, 0.01), 1.0 - self.left)
        self.height = min(max(self.height, 0.01), 1.0 - self.top)
        return self


@dataclass
class Settings:
    # OpenAI
    model: str = "gpt-4.1-mini"
    reasoning_effort: str = ""          # "", "minimal", "low", "medium", "high" (reasoning models only)
    max_output_tokens: int = 900
    request_timeout_s: float = 45.0
    base_url: str = ""                  # optional override (e.g. Azure/OpenAI-compatible proxy)

    # Answers
    answer_mode: str = "standard"
    # What Ctrl+Enter sends: "screen_lines" (the last screen_line_count caption lines as wrapped on
    # screen; short, so ChatGPT replies fast), "last_sentences" (the last last_sentence_count caption sentences; short,
    # so ChatGPT replies fast), "page_captions" (everything in Meet's caption area), "recent_captions" (the original captions of the last
    # recent_caption_seconds; ChatGPT finds the question), "latest_question" (extracted question,
    # plus a little context when incomplete) or "paragraphs" (last paragraphs + earlier context).
    send_mode: str = "screen_lines"
    screen_line_count: int = 3
    last_sentence_count: int = 3
    page_caption_max_chars: int = 12000
    recent_caption_seconds: int = 30
    max_question_chars: int = 240        # upper bound for question + context sent per Ctrl+Enter
    min_send_interval_s: float = 2.0     # presses closer together than this are ignored
    duplicate_similarity: float = 0.9    # >= this similar to the previous send = duplicate (skipped)
    review_before_send: bool = False     # show an editable preview before anything is sent
    answer_style: str = DEFAULT_ANSWER_STYLE
    question_from_anyone: bool = True    # latest question may come from my own captions too
    caption_min_wait_ms: int = 1500       # on Ctrl+Enter, always give Meet this long to show the last words
    caption_settle_ms: int = 600          # ...then wait until captions stop changing this long (max 4 s in total)
    question_paragraphs: int = 2
    include_context_paragraphs: int = 1

    # Interview context
    resume_file: str = ""
    job_description_file: str = ""
    company_name: str = ""
    industry: str = ""
    tech_stack: str = ""
    extra_context: str = ""
    self_speaker_names: list[str] = field(default_factory=lambda: ["You"])

    # Capture
    capture_mode: str = "auto"
    capture_interval_ms: int = 250
    window_hwnd: int = 0                # last selected Chrome window (0 = auto-detect Meet)
    caption_region_names: list[str] = field(default_factory=lambda: ["Captions"])
    # Zoom web client: HTML class of the subtitle container (Chrome exposes it as UIA ClassName)
    caption_class_hints: list[str] = field(default_factory=lambda: ["live-transcription-subtitle"])
    caption_ignore_strings: list[str] = field(default_factory=lambda: [
        "arrow_downward", "Jump to bottom", "Caption settings", "settings", "close",
    ])
    paragraph_finalize_s: float = 1.6
    caption_buffer_paragraphs: int = 40  # small rolling buffer; the whole interview is not kept
    auto_fallback_after_s: float = 10.0
    ocr_region: OcrRegion = field(default_factory=OcrRegion)
    ocr_language: str = "en-US"
    ocr_capture_method: str = "window"  # "window" (PrintWindow, works when occluded) or "screen"
    ocr_speaker_heuristic: bool = True

    # ChatGPT app / chatgpt.com
    answer_target: str = "chatgpt"      # what Ctrl+Enter does: "chatgpt", "api" (needs a key) or "both"
    chatgpt_hwnd: int = 0               # 0 = auto-detect a ChatGPT window
    chatgpt_auto_send: bool = False     # press Enter after pasting
    chatgpt_restore_focus: bool = True  # go back to the meeting after sending (only with auto-send)
    chatgpt_keep_on_top: bool = False   # keep the ChatGPT window above other windows
    confirm_conversation: bool = True   # confirm the ChatGPT conversation once per session before sending

    # Hotkeys
    hotkeys: HotkeySettings = field(default_factory=HotkeySettings)

    # Appearance
    opacity: float = 0.94
    font_size: int = 12
    theme: str = "system"
    window_geometry: list[int] = field(default_factory=list)  # x, y, w, h
    no_activate: bool = True            # floating window never takes keyboard focus

    # Logging
    log_level: str = "INFO"

    # Captured questions saved to a daily text file on every Ctrl+Enter
    save_captions: bool = True
    save_transcript: bool = False       # transcript_<session>.txt of the (small) caption buffer
    captions_folder: str = ""           # "" = Documents\MeetAIAssistant\captions

    settings_version: int = SETTINGS_VERSION

    # ------------------------------------------------------------------ io
    def validate(self) -> "Settings":
        if self.answer_mode not in ANSWER_MODES:
            self.answer_mode = "standard"
        if self.send_mode not in SEND_MODES:
            self.send_mode = "screen_lines"
        self.screen_line_count = int(min(max(self.screen_line_count, 1), 10))
        self.last_sentence_count = int(min(max(self.last_sentence_count, 1), 10))
        self.recent_caption_seconds = int(min(max(self.recent_caption_seconds, 5), 600))
        if self.answer_target not in ANSWER_TARGETS:
            self.answer_target = "chatgpt"
        self.max_question_chars = int(min(max(self.max_question_chars, 40), 2000))
        self.min_send_interval_s = float(min(max(self.min_send_interval_s, 0.0), 30.0))
        self.duplicate_similarity = float(min(max(self.duplicate_similarity, 0.5), 1.0))
        self.caption_buffer_paragraphs = int(min(max(self.caption_buffer_paragraphs, 5), 500))
        if not self.answer_style.strip():
            self.answer_style = DEFAULT_ANSWER_STYLE
        if self.capture_mode not in CAPTURE_MODES:
            self.capture_mode = "auto"
        if self.theme not in THEMES:
            self.theme = "system"
        self.capture_interval_ms = int(min(max(self.capture_interval_ms, 50), 5000))
        self.question_paragraphs = int(min(max(self.question_paragraphs, 1), 6))
        self.caption_settle_ms = int(min(max(self.caption_settle_ms, 0), 2000))
        self.caption_min_wait_ms = int(min(max(self.caption_min_wait_ms, 0), 3500))
        self.include_context_paragraphs = int(min(max(self.include_context_paragraphs, 0), 4))
        self.opacity = float(min(max(self.opacity, 0.3), 1.0))
        self.font_size = int(min(max(self.font_size, 8), 32))
        self.max_output_tokens = int(min(max(self.max_output_tokens, 100), 8000))
        if self.ocr_capture_method not in ("window", "screen"):
            self.ocr_capture_method = "window"
        self.ocr_region.clamp()
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        s = cls()
        known = {f.name for f in fields(cls)}
        for key, value in (data or {}).items():
            if key not in known:
                continue
            if key == "hotkeys" and isinstance(value, dict):
                hk = HotkeySettings()
                for k, v in value.items():
                    if hasattr(hk, k) and isinstance(v, str):
                        setattr(hk, k, v)
                s.hotkeys = hk
            elif key == "ocr_region" and isinstance(value, dict):
                r = OcrRegion()
                for k, v in value.items():
                    if hasattr(r, k):
                        setattr(r, k, type(getattr(r, k))(v))
                s.ocr_region = r
            else:
                setattr(s, key, value)
        if int((data or {}).get("settings_version", 1)) < 2:
            # Version 2 follows the interview spec: ChatGPT (no API key), latest question only,
            # no full-transcript file. Older saved values are replaced once.
            s.answer_target = "chatgpt"
            s.save_transcript = False
        if int((data or {}).get("settings_version", 1)) < 3:
            # Version 3: in real calls the extracted question was often wrong, so Ctrl+Enter
            # sends the original captions of the last 30 s and ChatGPT picks the question.
            s.send_mode = "recent_captions"
        if int((data or {}).get("settings_version", 1)) < 4:
            # Version 4: send everything in Meet's caption area (user request).
            s.send_mode = "page_captions"
        if int((data or {}).get("settings_version", 1)) < 5:
            # Version 5: all page captions made ChatGPT slow; send only the last 3 sentences (user request).
            s.send_mode = "last_sentences"
        if int((data or {}).get("settings_version", 1)) < 6:
            # Version 6: the last 2-3 caption lines as shown on screen (user request).
            s.send_mode = "screen_lines"
        if int((data or {}).get("settings_version", 1)) < 8:
            # Version 8: English (en-US) interviews. Japanese OCR becomes English OCR, and the old
            # Japanese default answer style becomes the English one (an edited style is kept).
            # Furigana settings from older files are dropped (unknown keys are skipped above).
            if s.ocr_language.casefold() in ("ja-jp", "ja", "japanese"):
                s.ocr_language = "en-US"
            if s.answer_style in _LEGACY_ANSWER_STYLES:
                s.answer_style = DEFAULT_ANSWER_STYLE
        s.settings_version = SETTINGS_VERSION
        return s.validate()


class SettingsStore:
    """Thread-safe load/save of Settings plus API-key handling."""

    def __init__(self, path: Path | None = None):
        self.path = path or (app_home() / "settings.json")
        self._lock = threading.Lock()

    def load(self) -> Settings:
        with self._lock:
            if not self.path.exists():
                s = Settings()
            else:
                try:
                    s = Settings.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
                except Exception as exc:  # corrupted file -> defaults, keep a backup
                    log.warning("settings.json unreadable (%s); using defaults", exc)
                    try:
                        self.path.replace(self.path.with_suffix(".corrupt.json"))
                    except OSError:
                        pass
                    s = Settings()
        env_model = os.environ.get("OPENAI_MODEL")
        if env_model and not self.path.exists():
            s.model = env_model
        return s.validate()

    def save(self, settings: Settings) -> None:
        settings.validate()
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(settings.to_dict(), indent=2), encoding="utf-8")
            tmp.replace(self.path)

    # --------------------------------------------------------------- api key
    @staticmethod
    def get_api_key() -> str:
        try:
            import keyring
            key = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
            if key:
                return key
        except Exception as exc:
            log.debug("keyring unavailable: %s", type(exc).__name__)
        return os.environ.get("OPENAI_API_KEY", "").strip()

    @staticmethod
    def api_key_source() -> str:
        try:
            import keyring
            if keyring.get_password(KEYRING_SERVICE, KEYRING_USER):
                return "Windows Credential Manager"
        except Exception:
            pass
        return "environment/.env" if os.environ.get("OPENAI_API_KEY") else "not set"

    @staticmethod
    def set_api_key(key: str) -> bool:
        """Store key in Windows Credential Manager. Returns False if unavailable."""
        try:
            import keyring
            if key:
                keyring.set_password(KEYRING_SERVICE, KEYRING_USER, key.strip())
            else:
                try:
                    keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
                except Exception:
                    pass
            return True
        except Exception as exc:
            log.error("Could not store API key in Credential Manager: %s", type(exc).__name__)
            return False
