"""Rolling caption buffer.

Capture sources (UI Automation, OCR, simulator) deliver *snapshots*: the list
of caption blocks currently visible in Google Meet, oldest first. Meet keeps
re-rendering the same block while a person speaks ("Can you explain" ->
"Can you explain how React" -> "...memoization works?"), revises earlier
words, and scrolls long captions so the beginning of a block disappears.

This module turns that stream of snapshots into a list of distinct
paragraphs:

* growth / revision / scrolling of a visible block updates one paragraph,
* blocks that are still on screen but unchanged are not re-added,
* paragraphs are never merged across speakers,
* a paragraph is finalized after a silence, a speaker change or a new block.

Pure Python, no Windows dependencies, fully unit-tested.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Callable, Iterable, Sequence

_WS_RE = re.compile(r"\s+")
_WORD_CLEAN_RE = re.compile(r"[^\w']+", re.UNICODE)
# English (and other space-separated) captions are split on whitespace. Chinese/Japanese
# captions have no spaces between words, so each CJK character (and CJK punctuation) is its own token.
_CJK = "\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
_TOKEN_RE = re.compile(f"\\s*(?:[{_CJK}]|[^\\s{_CJK}]+)")
_CJK_RE = re.compile(f"[{_CJK}]")


@dataclass(frozen=True)
class CaptionBlock:
    """One caption block as seen on screen in a single snapshot."""
    text: str
    speaker: str | None = None


@dataclass
class Paragraph:
    id: int
    speaker: str | None
    words: list[str]
    started: float
    updated: float
    finalized: bool = False
    revisions: int = 0
    # (time, number of words) each time the paragraph changed. Meet keeps a long monologue in
    # one block, so this tells which part of a paragraph appeared in the last N seconds.
    marks: list[tuple[float, int]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return join_tokens(self.words)

    def words_since(self, cutoff: float) -> list[str]:
        """The words that appeared at or after ``cutoff``."""
        if self.updated < cutoff:
            return []
        if self.started >= cutoff or not self.marks:
            return list(self.words)
        known = 0
        for t, n in self.marks:
            if t < cutoff:
                known = n
            else:
                break
        return list(self.words[min(known, len(self.words)):])


@dataclass
class CapturedQuestion:
    text: str                     # what is sent to the model as the question
    paragraphs: list[Paragraph]
    context: str = ""             # optional preceding conversation (short)
    speakers: list[str] = field(default_factory=list)
    captured_at: float = field(default_factory=time.time)
    full_text: str = ""           # everything captured, when ``text`` is only the last question
    since_last: bool | None = None  # "new captions" mode: True after an earlier send, False for the first
    mark: dict[int, list[str]] = field(default_factory=dict)  # bookmark to store once this was sent


def split_sentences(text: str) -> list[str]:
    from app.processing.question_extractor import split_sentences as _split
    return _split(text)


def extract_last_question(text: str, max_chars: int = 240) -> str:
    """Kept for compatibility; see app.processing.question_extractor."""
    from app.processing.question_extractor import extract_latest_question
    return extract_latest_question(text, max_chars)


def page_captions_question(blocks, max_chars: int = 12000) -> "CapturedQuestion | None":
    """All caption blocks shown on the meeting page, unchanged, as "Speaker: text" lines."""
    lines = [f"{b.speaker}: {normalize_text(b.text)}" if b.speaker else normalize_text(b.text)
             for b in blocks if normalize_text(b.text)]
    if not lines:
        return None
    text = "\n".join(lines)
    if len(text) > max_chars:  # keep the newest part
        text = "…" + text[-(max_chars - 1):]
    speakers = []
    for b in blocks:
        if b.speaker and b.speaker not in speakers:
            speakers.append(b.speaker)
    return CapturedQuestion(text=text, paragraphs=[], speakers=speakers, full_text=text)


def last_sentences_question(blocks, count: int = 3, max_chars: int = 800) -> "CapturedQuestion | None":
    """Only the last ``count`` caption sentences (newest blocks first), as "Speaker: text" lines.

    ``blocks`` are objects with ``speaker`` and ``text`` (caption blocks or paragraphs).
    Keeps the message short so ChatGPT answers faster.
    """
    picked: list[tuple[str, list[str]]] = []
    need = max(1, int(count))
    for b in reversed(list(blocks)):
        if need <= 0:
            break
        sentences = split_sentences(b.text)
        if not sentences:
            continue
        take = sentences[-need:]
        need -= len(take)
        picked.append((b.speaker or "", take))
    if not picked:
        return None
    picked.reverse()
    lines = []
    for spk, sents in picked:
        body = " ".join(sents)
        lines.append(f"{spk}: {body}" if spk else body)
    text = "\n".join(lines)
    if len(text) > max_chars:  # one very long unpunctuated sentence: keep the newest part
        text = "…" + text[-(max_chars - 1):]
    speakers = []
    for spk, _ in picked:
        if spk and spk not in speakers:
            speakers.append(spk)
    return CapturedQuestion(text=text, paragraphs=[], speakers=speakers, full_text=text)


def normalize_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def tokenize(text: str) -> list[str]:
    """Words for space-separated languages, single characters for CJK.

    A token keeps the space that preceded it (" ai"), so joining restores the
    original spacing, e.g. "tell me about Node.js" (and mixed CJK text such as "aiエンジニア").
    """
    tokens = _TOKEN_RE.findall(normalize_text(text))
    if tokens:
        tokens[0] = tokens[0].lstrip()
    return tokens


def join_tokens(tokens: Sequence[str]) -> str:
    """Inverse of tokenize. Tokens without a leading space that join two non-CJK
    words (merged from different snapshots) still get one."""
    out: list[str] = []
    for tok in tokens:
        if out and not tok[:1].isspace() and not (_CJK_RE.match(tok) or _CJK_RE.match(out[-1][-1:])):
            out.append(" ")
        out.append(tok)
    return "".join(out).strip()


_INLINE_SPEAKER_RE = re.compile(r"^((?:[A-Z][\w'.-]*)(?: [A-Z][\w'.-]*){0,3}|You):\s+(\S.*)$")


def split_inline_speaker(text: str) -> tuple[str | None, str]:
    """'Jane Doe: How would you…' -> ('Jane Doe', 'How would you…') (Zoom style).

    Only name-like prefixes (1–4 capitalized words, or 'You') are split off;
    anything else is returned unchanged with no speaker.
    """
    m = _INLINE_SPEAKER_RE.match(text.strip())
    if not m:
        return None, text
    return m.group(1), m.group(2)


def _key(word: str) -> str:
    """Comparison key for a word: case/punctuation-insensitive (punctuation-only tokens keep themselves)."""
    return _WORD_CLEAN_RE.sub("", word.lower()) or word.strip()


def _keys(words: Sequence[str]) -> list[str]:
    return [_key(w) for w in words]


def _same_speaker(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return True  # unknown speaker never blocks a match, but is never invented either
    return a.strip().casefold() == b.strip().casefold()


def merge_words(old: list[str], new: list[str], head_tolerance: int = 3,
                allow_revision: bool = True, fuzzy_ratio: float = 0.85) -> list[str] | None:
    """Try to interpret ``new`` as an update of ``old``.

    Returns the merged word list, or ``None`` if ``new`` is unrelated.
    Handles: identical text, pure growth, revision of trailing/leading words,
    OCR misreads, and scrolled windows (``new`` starts somewhere inside ``old``).

    With ``allow_revision=False`` (used for finished paragraphs) ``new`` may
    only continue ``old``; near-duplicates are absorbed (``old`` returned).
    """
    if not old:
        return list(new)
    if not new:
        return list(old)
    ok, nk = _keys(old), _keys(new)
    if ok == nk:
        return list(new)  # same words, maybe different punctuation/casing -> take latest
    # The usual case in a long talk: ``new`` continues ``old`` word for word, and the start of ``old``
    # may have scrolled away. Checked before the fuzzy match, which would drop that start.
    for k in range(min(len(ok), len(nk)), max(3, len(nk) // 2) - 1, -1):
        if ok[-1] == nk[k - 1] and ok[-k:] == nk[:k]:
            return list(old[:-k]) + list(new)
    # Same words with a few revised / misread (Meet corrections, OCR noise). Only the end of ``old``
    # is compared, because the start may have scrolled away; that start is kept.
    if min(len(ok), len(nk)) >= 5:
        offset = max(0, len(ok) - len(nk) - 8)
        blocks = [b for b in SequenceMatcher(None, ok[offset:], nk, autojunk=False).get_matching_blocks() if b.size]
        if blocks:
            tail_len = len(ok) - offset
            scrolled = max(0, blocks[0].a - blocks[0].b)
            if 2 * sum(b.size for b in blocks) >= fuzzy_ratio * (tail_len - scrolled + len(nk)):
                last = blocks[-1]
                grew = len(nk) - (last.b + last.size) > tail_len - (last.a + last.size)
                if not allow_revision and not grew:
                    return list(old)
                return list(old[:offset + scrolled]) + list(new)
    sm = SequenceMatcher(None, ok, nk, autojunk=False)
    # Rolling window (Live Captions, long Meet blocks): the end of ``old`` is the start of ``new``.
    # Checked explicitly because the longest common run can be an earlier, equally long repeat
    # (e.g. a repeated "you know") and then the continuation would be missed.
    min_overlap = 6 if _CJK_RE.match(old[0][:1] or "") or _CJK_RE.match(new[0][:1] or "") else 3
    need_overlap = min(min_overlap, len(ok), len(nk))
    for start in range(0, min(head_tolerance, len(nk) - 1) + 1):
        for k in range(min(len(ok), len(nk) - start), need_overlap - 1, -1):
            if ok[-k:] == nk[start:start + k]:
                if len(ok) - k <= start:
                    return list(new)  # growth, or Meet revised the first words: keep the new version
                return list(old) + list(new[start + k:])  # the start of old scrolled away
    m = sm.find_longest_match(0, len(ok), 0, len(nk))
    if m.size == 0:
        return None
    # CJK tokens are single characters, so demand a longer overlap before calling it the same text.
    min_overlap = 6 if _CJK_RE.match(old[0][:1] or "") or _CJK_RE.match(new[0][:1] or "") else 3
    need = min(min_overlap, len(ok), len(nk))
    if m.size < need:
        return None
    a_end = m.a + m.size
    # ``new`` fully contained in ``old`` (old block still visible, or a scrolled view)
    if m.size == len(nk):
        return list(old)
    # The match must start near the beginning of ``new`` (new continues from it)
    if m.b > head_tolerance:
        return None
    if not allow_revision and a_end < len(ok):
        return None
    # ...and reach (close to) the end of ``old`` (otherwise it's a recap, not a continuation)
    if a_end < len(ok) - 2:
        # allow revision of the tail: enough of old matched overall
        ratio_matched = sum(b.size for b in sm.get_matching_blocks()) / max(len(ok), 1)
        if not (m.a <= head_tolerance and ratio_matched >= 0.6):
            return None
    # new covers from the beginning -> take new entirely (keeps Meet's revisions)
    prefix_len = max(0, m.a - m.b)
    return list(old[:prefix_len]) + list(new)


def _drop_seen_words(old: str, new: str) -> str:
    """``new`` without its leading words that continue to (nearly) the end of ``old``.

    Covers a caption that grew ("old" -> "old new") and one whose start scrolled away. Up to 3
    last words of ``old`` may differ, because captions revise their latest words.
    """
    words = tokenize(new)
    ok, nk = _keys(tokenize(old)), _keys(words)
    need = min(3, len(ok))
    best = 0
    for i in range(len(ok)):
        n = 0
        while i + n < len(ok) and n < len(nk) and ok[i + n] == nk[n]:
            n += 1
        if n > best and n >= need and i + n >= len(ok) - 3:
            best = n
    return join_tokens(words[best:]) if best else new


def drop_seen_captions(old: Sequence[tuple[str | None, str]],
                       new: Sequence[tuple[str | None, str]]) -> list[tuple[str | None, str]]:
    """The (speaker, text) entries of ``new`` that were not already on screen in ``old``.

    Entries are caption blocks or caption lines, oldest first. Only a leading run is dropped, so
    something said again later is kept.
    """
    if not old or not new:
        return list(new)
    best = 0
    for i in range(len(old)):
        n = 0
        while i + n < len(old) and n < len(new) and tuple(old[i + n]) == tuple(new[n]):
            n += 1
        best = max(best, n)
    rest = list(new[best:])
    if rest and _same_speaker(old[-1][0], rest[0][0]):  # the newest old entry kept growing
        text = _drop_seen_words(old[-1][1], rest[0][1])
        rest = ([(rest[0][0], text)] if text else []) + rest[1:]
    return rest


MAX_NEW_CHARS = 9000  # ChatGPT turns pastes over 10,000 characters into a file attachment
LEFT_OUT = "(earlier captions left out) …"


# Words that need no answer, in English and Spanish. "yes", "no", "right", "sure", "sí" and "claro"
# are not here: they can be real answers.
_FILLER_RE = re.compile(
    r"(?:(?:okay|ok|awesome|great|perfect|cool|nice|excellent|wonderful|amazing|wow|alright|all right|thanks|"
    r"thank you|got it|i see|sounds good|makes sense|oh|ah|um|uh|hmm+|mm+|mhm+|mm ?hmm+|uh ?huh|"
    r"vale|perfecto|genial|excelente|estupendo|de acuerdo|muy bien|bueno|gracias|muchas gracias|"
    r"entiendo|entendido|ya veo|ajá|eh)(?: |$))+")
_SENTENCE_END_RE = re.compile(r"[.?!\u3002\uff1f\uff01][\"')\]]*$")
CONTINUED_WITHIN_S = 3.0   # speech going on this soon after the bookmark belongs to the same sentence
MAX_REPEATED_WORDS = 30


def is_filler(text: str) -> bool:
    """True for "Okay.", "Got it, thanks." and the like. "Okay?" is a question, so it is not."""
    keys = " ".join(k for k in (_WORD_CLEAN_RE.sub("", w.lower()) for w in text.split()) if k)
    return "?" not in text and "¿" not in text and (not keys or _FILLER_RE.fullmatch(keys) is not None)


def _resume_index(para: "Paragraph", start: int) -> int:
    """Where to start when ``para.words[:start]`` were sent: normally ``start``, but the beginning of the
    sentence if the bookmark is in the middle of it and the speaker simply went on."""
    words = para.words
    if not 0 < start < len(words) or _SENTENCE_END_RE.search(words[start - 1]):
        return start
    before = [t for t, n in para.marks if n <= start]
    after = [t for t, n in para.marks if n > start]
    if not before or not after or after[-1] < before[-1]:
        return start
    if min(t for t in after if t >= before[-1]) - before[-1] > CONTINUED_WITHIN_S:
        return start
    first = start
    while first > 0 and start - first < MAX_REPEATED_WORDS and not _SENTENCE_END_RE.search(words[first - 1]):
        first -= 1
    return first


def _sent_word_count(sent: Sequence[str], words: Sequence[str]) -> int:
    """How many of ``words`` were already sent, when ``sent`` is an earlier version of them.

    Works on positions, so repeated words do not matter. Captions may have revised words since:
    when unsure, words count as not sent (sent twice is harmless, a missing question is not).
    """
    ok, nk = _keys(sent), _keys(words)
    same = 0
    while same < min(len(ok), len(nk)) and ok[same] == nk[same]:
        same += 1
    if same == len(ok) or same == len(nk):
        return same
    a, b = ok[same:], nk[same:]
    end_a = end_b = 0
    for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        # A short match further away is another use of the same word, not the same place.
        if m.size and abs(m.a - m.b) <= max(1, m.size // 2):
            end_a, end_b = m.a + m.size, m.b + m.size
    left = len(a) - end_a
    if left <= 3 and len(b) - end_b <= left:
        return len(nk)  # only the last few words were corrected; nothing was added
    return same + end_b


class CaptionBuffer:
    """Thread-safe rolling buffer of caption paragraphs."""

    def __init__(
        self,
        max_paragraphs: int = 40,
        finalize_after_s: float = 1.6,
        match_lookback: int = 8,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._paras: deque[Paragraph] = deque(maxlen=max_paragraphs)
        # Paragraphs that fell out of the rolling buffer, kept (text only, never sent anywhere)
        # so the whole interview can be saved as a transcript at the end.
        self._archive: list[Paragraph] = []
        self._finalize_after = finalize_after_s
        self._lookback = match_lookback
        self._clock = clock
        self._lock = threading.RLock()
        self._next_id = 1
        # Bookmarks: destination (ChatGPT conversation) -> {paragraph id: its words when last sent}
        self._marks: dict[str, dict[int, list[str]]] = {}
        self._visible: list[int] = []    # paragraph ids of the last snapshot, top to bottom
        self.version = 0                 # increments on every content change
        self.last_text_time: float | None = None
        self.last_content_change: float = 0.0   # clock time of the last caption text change

    # ------------------------------------------------------------ updating
    def update(self, blocks: Iterable[CaptionBlock], now: float | None = None) -> bool:
        """Apply one snapshot. Returns True if the buffer content changed."""
        now = self._clock() if now is None else now
        changed = False
        blocks = list(blocks)
        with self._lock:
            visible: list[int] = []
            above: Paragraph | None = None  # paragraph of the block above, if it was already known
            for block in blocks:
                words = tokenize(block.text)
                if not words:
                    continue
                speaker = normalize_text(block.speaker) if block.speaker else None
                self.last_text_time = now
                known = self._next_id
                block_changed, para = self._apply_block(speaker or None, words, now, above, len(blocks))
                if block_changed:
                    changed = True
                    self.last_content_change = now
                visible.append(para.id)
                if para.id < known:
                    above = para
            self._visible = visible
            if self._finalize_stale(now):
                changed = True
            if changed:
                self.version += 1
        return changed

    def _apply_block(self, speaker: str | None, words: list[str], now: float, above: Paragraph | None = None,
                     shown: int = 1) -> tuple[bool, Paragraph]:
        """Match one block to its paragraph, or start a new one. Returns (changed, paragraph).

        Blocks come in screen order, so a block belongs to a paragraph after ``above``. That is how a
        short "Why?" is told apart from an earlier sentence that contains "why".
        """
        recent = list(self._paras)[-max(self._lookback, shown + 1):]
        if above is not None:
            candidates = [p for p in recent if p.id > above.id]
        else:  # top block: what was on screen before, else the most recent paragraph
            on_screen = [p for p in recent if p.id in self._visible]
            candidates = on_screen + [p for p in reversed(recent) if p.id not in self._visible]
        # After an empty screen a few words are new speech, even if an older sentence contains them.
        fresh = not self._visible and len(words) < 5

        def is_inside(para: Paragraph) -> bool:
            return f" {' '.join(_keys(words))} " in f" {' '.join(_keys(para.words))} "

        for para in candidates:
            if not _same_speaker(para.speaker, speaker):
                continue
            if fresh and len(words) < len(para.words) and is_inside(para):
                continue
            merged = merge_words(para.words, words, allow_revision=not para.finalized)
            if merged is None:
                continue
            if _keys(merged) == _keys(para.words) and merged == para.words:
                return False, para  # unchanged block still on screen
            if _keys(merged) == _keys(para.words):
                para.words = merged  # punctuation/casing refinement only
                para.updated = now
                para.marks.append((now, len(merged)))
                return True, para
            # An older paragraph is updated in place (Meet corrects blocks that are still on screen).
            # A fragment of a few words proves nothing: "Yes." is not the start of a later "Yes, I
            # did", and the whole talk that followed such a fragment used to be ignored.
            if para.finalized and len(para.words) < 5 and para is not self._latest_for(para.speaker):
                continue
            para.words = merged
            para.updated = now
            para.marks.append((now, len(merged)))
            if len(para.marks) > 4000:
                del para.marks[:2000]
            para.revisions += 1
            if para.finalized:
                para.finalized = False  # speaker resumed after a pause
            if para.speaker is None and speaker:
                para.speaker = speaker
            return True, para
        # Same place on screen, but the first few words were rewritten completely
        if above is not None or shown == len(self._visible) == 1:
            para = next((p for p in recent if p.id in self._visible and (above is None or p.id > above.id)), None)
            if (para is not None and not para.finalized and len(para.words) <= 5
                    and _same_speaker(para.speaker, speaker)):
                para.words = words
                para.updated = now
                para.marks.append((now, len(words)))
                para.revisions += 1
                return True, para
        # Part of a paragraph that could not be merged with it -> nothing new
        for para in candidates:
            if not fresh and _same_speaker(para.speaker, speaker) and is_inside(para):
                return False, para
        # Genuinely new paragraph: everything before it is complete
        for para in self._paras:
            para.finalized = True
        if self._paras.maxlen is not None and len(self._paras) == self._paras.maxlen:
            old = self._paras[0]
            self._archive.append(Paragraph(old.id, old.speaker, list(old.words), old.started, old.updated, True))
        self._paras.append(Paragraph(self._next_id, speaker, words, now, now, marks=[(now, len(words))]))
        self._next_id += 1
        return True, self._paras[-1]

    def _latest_for(self, speaker: str | None) -> Paragraph | None:
        for para in reversed(self._paras):
            if _same_speaker(para.speaker, speaker):
                return para
        return None

    def _finalize_stale(self, now: float) -> bool:
        changed = False
        for para in self._paras:
            if not para.finalized and now - para.updated >= self._finalize_after:
                para.finalized = True
                changed = True
        return changed

    def tick(self, now: float | None = None) -> bool:
        """Finalize paragraphs after silence (call when no captions are visible)."""
        now = self._clock() if now is None else now
        with self._lock:
            self._visible = []
            changed = self._finalize_stale(now)
            if changed:
                self.version += 1
            return changed

    def clear(self) -> None:
        """Start over: forget the rolling buffer and the archived interview."""
        with self._lock:
            self._paras.clear()
            self._archive.clear()
            self._marks.clear()
            self._visible = []
            self.version += 1

    def all_paragraphs(self) -> list[Paragraph]:
        """Every paragraph since the start (or the last clear): archive + rolling buffer, oldest first."""
        with self._lock:
            archived = [Paragraph(p.id, p.speaker, list(p.words), p.started, p.updated, True)
                        for p in self._archive]
        return archived + self.paragraphs()

    @property
    def has_marks(self) -> bool:
        return bool(self._marks)

    def mark_sent(self, destination: str, mark: dict[int, list[str]]) -> None:
        """Move the bookmark. Call only after ``build_new_question``'s text really was sent."""
        with self._lock:
            self._marks[destination] = mark

    def move_mark(self, old: str, new: str) -> None:
        """The conversation ``old`` is now called ``new``: its bookmark goes with it."""
        with self._lock:
            if old in self._marks:
                self._marks[new] = self._marks.pop(old)

    def build_new_question(self, destination: str, max_chars: int = MAX_NEW_CHARS) -> CapturedQuestion | None:
        """Everything said since the last send to ``destination`` (everything so far, the first time).

        None if there is nothing new, or only "okay", "great" and the like.
        """
        with self._lock:
            paras = self.all_paragraphs()
            sent = self._marks.get(destination)
        rows: list[tuple[str | None, str]] = []
        only_filler = True
        for p in paras:
            old = (sent or {}).get(p.id)
            start = _sent_word_count(old, p.words) if old else 0
            if start >= len(p.words):
                continue
            only_filler = only_filler and is_filler(join_tokens(p.words[start:]))
            text = join_tokens(p.words[_resume_index(p, start):])
            if rows and rows[-1][0] == p.speaker:
                rows[-1] = (p.speaker, f"{rows[-1][1]} {text}")
            else:
                rows.append((p.speaker, text))
        if only_filler:  # the bookmark stays, so these words are part of the next message
            return None
        text = "\n".join(f"{speaker}: {t}" if speaker else t for speaker, t in rows)
        if len(text) > max_chars:  # keep the newest part, from a whole word
            text = LEFT_OUT + text[-(max_chars - len(LEFT_OUT)):].partition(" ")[2]
        speakers = list(dict.fromkeys(speaker for speaker, _ in rows if speaker))
        return CapturedQuestion(text=text, paragraphs=[], speakers=speakers, full_text=text,
                                since_last=sent is not None, mark={p.id: p.words for p in paras})

    def now(self) -> float:
        return self._clock()

    # ------------------------------------------------------------- reading
    def paragraphs(self) -> list[Paragraph]:
        with self._lock:
            return [Paragraph(p.id, p.speaker, list(p.words), p.started, p.updated,
                              p.finalized, p.revisions, list(p.marks)) for p in self._paras]

    def recent_captions(self, seconds: float, now: float | None = None) -> list[tuple[str | None, str]]:
        """(speaker, text) for the last ``seconds`` of caption activity, oldest first.

        The window ends at the latest caption words, not at the key press: in a real call
        the user paused >30 s before pressing and a press-anchored window came back empty.
        """
        now = self._clock() if now is None else now
        anchor = min(now, self.last_content_change) if self.last_content_change else now
        cutoff = anchor - seconds
        out: list[tuple[str | None, str]] = []
        for p in self.paragraphs():
            words = p.words_since(cutoff)
            text = join_tokens(words)
            if text:
                out.append((p.speaker, text))
        return out

    def build_recent_question(self, seconds: float, max_chars: int = 4000,
                              now: float | None = None) -> CapturedQuestion | None:
        """The original captions of the last ``seconds`` as "Speaker: text" lines (newest kept if too long)."""
        recent = self.recent_captions(seconds, now)
        if not recent:
            return None
        lines = [f"{spk}: {txt}" if spk else txt for spk, txt in recent]
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = "…" + text[-(max_chars - 1):]
        speakers = []
        for spk, _ in recent:
            if spk and spk not in speakers:
                speakers.append(spk)
        return CapturedQuestion(text=text, paragraphs=[], speakers=speakers, full_text=text)

    def transcript_text(self) -> str:
        """The rolling buffer as "Speaker: text" lines (all speakers, you included)."""
        return "\n".join(f"{p.speaker or 'Unknown'}: {p.text}" for p in self.paragraphs())

    def completed_paragraphs(self, n: int = 2) -> list[Paragraph]:
        return [p for p in self.paragraphs() if p.finalized][-n:]

    def build_question(
        self,
        n: int = 2,
        self_names: Sequence[str] = ("You",),
        context_paragraphs: int = 1,
        max_context_chars: int = 600,
        last_sentence_only: bool = False,
        max_question_chars: int = 240,
    ) -> CapturedQuestion | None:
        """Latest ``n`` distinct paragraphs, preferring the interviewer.

        The in-progress paragraph is included: people usually press the
        hotkey right as the interviewer finishes speaking. Paragraphs spoken
        by the user (``self_names``, Meet labels them "You") are skipped
        when other speakers exist; a user paragraph between interviewer
        paragraphs marks a question boundary.
        """
        paras = self.paragraphs()
        if not paras:
            return None
        selves = {s.casefold() for s in self_names if s}

        def is_self(p: Paragraph) -> bool:
            return bool(p.speaker) and p.speaker.casefold() in selves

        has_others = any(not is_self(p) for p in paras)
        chosen: list[Paragraph] = []
        idx = len(paras) - 1
        while idx >= 0 and len(chosen) < n:
            p = paras[idx]
            if has_others and is_self(p):
                if chosen:
                    break  # the user's own answer separates questions
            else:
                chosen.append(p)
            idx -= 1
        if not chosen:
            return None
        chosen.reverse()

        # Remove repeated fragments between chosen paragraphs.
        deduped: list[Paragraph] = []
        for p in chosen:
            pk = " ".join(_keys(p.words))
            if deduped:
                prev = deduped[-1]
                prevk = " ".join(_keys(prev.words))
                if pk and pk in prevk:
                    continue
                if prevk and prevk in pk and _same_speaker(prev.speaker, p.speaker):
                    deduped[-1] = p
                    continue
                if _same_speaker(prev.speaker, p.speaker):
                    merged = merge_words(prev.words, p.words)
                    if merged is not None and len(merged) < len(prev.words) + len(p.words):
                        deduped[-1] = Paragraph(prev.id, prev.speaker or p.speaker, merged,
                                                prev.started, p.updated, p.finalized)
                        continue
            deduped.append(p)

        speakers = [p.speaker for p in deduped if p.speaker]
        distinct = []
        for s in speakers:
            if s not in distinct:
                distinct.append(s)
        if len(distinct) <= 1:
            text = " ".join(p.text for p in deduped)
            if distinct:
                text = f"{distinct[0]}: {text}"
        else:
            text = "\n".join(f"{p.speaker or 'Unknown'}: {p.text}" for p in deduped)

        if last_sentence_only:
            question = extract_last_question(" ".join(p.text for p in deduped), max_question_chars)
            return CapturedQuestion(text=question, paragraphs=deduped, speakers=distinct, full_text=text)

        # Short preceding context (may include the user's own words).
        first_idx = next(i for i, p in enumerate(paras) if p.id == chosen[0].id)
        ctx_paras = paras[max(0, first_idx - context_paragraphs):first_idx] if context_paragraphs else []
        context = "\n".join(f"{p.speaker or 'Unknown'}: {p.text}" for p in ctx_paras)
        if len(context) > max_context_chars:
            context = "…" + context[-max_context_chars:]
        return CapturedQuestion(text=text, paragraphs=deduped, context=context, speakers=distinct)
