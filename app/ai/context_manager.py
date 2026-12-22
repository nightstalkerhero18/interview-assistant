"""Loads and caches interview context (resume, job description, company...)."""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from app.config.settings import Settings

log = logging.getLogger(__name__)

MAX_RESUME_CHARS = 12_000
MAX_JD_CHARS = 8_000


def read_document(path: str | Path, max_chars: int) -> str:
    """Read .txt/.md/.pdf/.docx into plain text (truncated). Empty string if unavailable."""
    if not path:
        return ""
    p = Path(path)
    if not p.is_file():
        log.warning("Context file not found: %s", p.name)
        return ""
    suffix = p.suffix.lower()
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader
            text = "\n".join((page.extract_text() or "") for page in PdfReader(str(p)).pages)
        elif suffix == ".docx":
            import docx
            text = "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
        else:
            text = p.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        log.warning("Could not read %s: %s", p.name, type(exc).__name__)
        return ""
    return clean_text(text, max_chars)


def clean_text(text: str, max_chars: int) -> str:
    """Trailing spaces and extra blank lines removed, truncated to ``max_chars``."""
    text = "\n".join(line.rstrip() for line in (text or "").splitlines())
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    text = text.strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[...truncated]"
    return text


@dataclass(frozen=True)
class InterviewContext:
    company: str = ""
    industry: str = ""
    tech_stack: str = ""
    extra: str = ""
    resume: str = ""
    job_description: str = ""

    def fingerprint(self) -> str:
        h = hashlib.sha256()
        for part in (self.company, self.industry, self.tech_stack, self.extra, self.resume, self.job_description):
            h.update(part.encode("utf-8", "replace"))
            h.update(b"\x00")
        return h.hexdigest()[:16]


class ContextManager:
    """Re-reads files only when their path or modification time changes."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, str]] = {}

    def _cached_read(self, path: str, max_chars: int) -> str:
        if not path:
            return ""
        try:
            mtime = Path(path).stat().st_mtime
        except OSError:
            return ""
        hit = self._cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
        text = read_document(path, max_chars)
        self._cache[path] = (mtime, text)
        log.info("Loaded context file %s (%d chars)", Path(path).name, len(text))
        return text

    def build(self, settings: Settings) -> InterviewContext:
        return InterviewContext(
            company=settings.company_name.strip(),
            industry=settings.industry.strip(),
            tech_stack=settings.tech_stack.strip(),
            extra=settings.extra_context.strip(),
            resume=self._cached_read(settings.resume_file, MAX_RESUME_CHARS),
            # Pasted text wins; the file is read only when no text was pasted.
            job_description=(clean_text(settings.job_description_text, MAX_JD_CHARS)
                             or self._cached_read(settings.job_description_file, MAX_JD_CHARS)),
        )
