"""The caption lines as they are shown on screen (text wrapped into rows).

Ctrl+Enter can send only the last few on-screen caption lines, which keeps the
ChatGPT message short. Chrome reports one bounding rectangle per wrapped line
of a text range (verified in real Chrome), and the start of each line is found
by hit-testing that rectangle. Sources without line geometry (Windows Live
Captions, OCR) use an estimate of the line width instead.
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

from app.capture.caption_buffer import CapturedQuestion, normalize_text

ScreenLine = tuple  # (speaker or None, text of one on-screen line)

# Characters that take a full column (Chinese, Japanese, Korean, full-width forms); a Latin letter
# takes half a column.
_WIDE_RE = re.compile(r"[ᄀ-ᅟ⺀-꓏가-힣豈-﫿︰-﹏＀-｠￠-￦]")
# Line width in full columns: Meet's caption area holds about 80 English letters (40 CJK
# characters) per line at a normal window size.
DEFAULT_LINE_WIDTH = 40


def merge_line_rects(flat: Sequence[float]) -> list[tuple[float, float, float, float]]:
    """UIA's flat (left, top, width, height) list -> one rectangle per screen row.

    Pieces of one row (e.g. two spans side by side) overlap vertically and are merged.
    """
    rects = [tuple(flat[i:i + 4]) for i in range(0, len(flat) - 3, 4)]
    rows: list[list[float]] = []
    for left, top, width, height in rects:
        if width <= 0 or height <= 0:
            continue
        if rows:
            r = rows[-1]
            overlap = min(r[1] + r[3], top + height) - max(r[1], top)
            if overlap > 0.5 * min(r[3], height):
                right = max(r[0] + r[2], left + width)
                r[0] = min(r[0], left)
                r[2] = right - r[0]
                continue
        rows.append([left, top, width, height])
    return [tuple(r) for r in rows]


def hit_test_line_starts(text_pattern, whole, max_rows: int = 24) -> tuple[str, list[int]] | None:
    """(text of ``whole``, character offset where each of its last ``max_rows`` screen lines starts).

    ``text_pattern``/``whole`` are a UIA IUIAutomationTextPattern and a text range in it. Each
    row's rectangle is hit-tested just inside its first character. Works for Chrome pages and for
    XAML text (Windows Live Captions). None if the geometry is unusable (then estimate instead).
    """
    from uiautomation.uiautomation import _AutomationClient
    core = _AutomationClient.instance().UIAutomationCore
    full = whole.GetText(-1) or ""
    rows = merge_line_rects(list(whole.GetBoundingRectangles() or ()))
    if not full or not rows:
        return None
    starts: list[int] = []
    for left, top, width, height in rows[-max_rows:]:
        at = text_pattern.RangeFromPoint(core.tagPOINT(int(left + min(3, width / 2)), int(top + height / 2)))
        at.MoveEndpointByRange(1, whole, 1)  # end of this range -> end of the whole text
        tail = at.GetText(-1) or ""
        if not tail or not full.endswith(tail):
            return None  # the point hit something else
        start = len(full) - len(tail)
        if starts and start <= starts[-1]:
            return None
        starts.append(start)
    return full, starts


def label_lines(full: str, starts: Sequence[int], speakers: Iterable[str]) -> list[ScreenLine]:
    """Cut ``full`` (the caption area's text, blocks separated by newlines) at the
    on-screen line ``starts`` and give each line its speaker. Speaker-name lines
    are dropped; they only set the speaker of the lines below them."""
    names = {normalize_text(s) for s in speakers if s}
    # speaker of each newline-separated segment, from the top of the caption area
    seg_speaker: list[tuple[int, int, str | None, bool]] = []  # (start, end, speaker, is_name)
    current: str | None = None
    pos = 0
    for seg in full.split("\n"):
        is_name = normalize_text(seg) in names
        if is_name:
            current = normalize_text(seg)
        seg_speaker.append((pos, pos + len(seg), current, is_name))
        pos += len(seg) + 1
    out: list[ScreenLine] = []
    bounds = list(starts) + [len(full)]
    for a, b in zip(bounds, bounds[1:]):
        # a row never spans two blocks; split at block boundaries in case a row was not reported
        for piece in full[a:b].split("\n"):
            if piece.strip():
                seg = next((s for s in seg_speaker if s[0] <= a < s[1] or s[0] == a == s[1]), None)
                if seg is not None and not seg[3]:
                    out.append((seg[2], piece))
            a += len(piece) + 1
    return out


def _width(ch: str) -> float:
    return 1.0 if _WIDE_RE.match(ch) else 0.5


def estimate_lines(blocks: Iterable, line_width: float = DEFAULT_LINE_WIDTH) -> list[ScreenLine]:
    """Wrap caption blocks (objects with ``speaker`` and ``text``) into estimated screen lines."""
    out: list[ScreenLine] = []
    for b in blocks:
        text = normalize_text(b.text)
        line, used = "", 0.0
        for ch in text:
            w = _width(ch)
            if line and used + w > line_width:
                cut = line.rfind(" ")  # break Latin text between words when possible
                if not _WIDE_RE.match(ch) and cut > 0 and ch != " ":
                    out.append((b.speaker, line[:cut + 1]))
                    line = line[cut + 1:]
                    used = sum(_width(c) for c in line)
                else:
                    out.append((b.speaker, line))
                    line, used = "", 0.0
            line += ch
            used += w
        if line.strip():
            out.append((b.speaker, line))
    return out


def screen_lines_question(lines: Sequence[ScreenLine], count: int = 3) -> CapturedQuestion | None:
    """The last ``count`` screen lines as "Speaker: text" rows (lines of one speaker joined)."""
    tail = [ln for ln in lines if normalize_text(ln[1])][-max(1, int(count)):]
    if not tail:
        return None
    rows: list[list] = []
    for spk, text in tail:
        if rows and rows[-1][0] == spk:
            rows[-1][1] += text
        else:
            rows.append([spk, text])
    text = "\n".join(f"{spk}: {normalize_text(t)}" if spk else normalize_text(t) for spk, t in rows)
    speakers = []
    for spk, _ in rows:
        if spk and spk not in speakers:
            speakers.append(spk)
    return CapturedQuestion(text=text, paragraphs=[], speakers=speakers, full_text=text)
