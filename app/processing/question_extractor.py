"""Extract the interviewer's latest question from noisy live captions.

Google Meet keeps appending one speaker's speech to one caption block, inserts
periods at pauses ("How long have you. Worked with React?") and rewrites words while people talk.
This module picks the most recent question and, only when that question is
incomplete or very short, adds the sentence before it as context. It never
adds words that were not in the captions.
"""
from __future__ import annotations

import re

from app.capture.caption_buffer import _CJK_RE, normalize_text

# Sentence ends: ? ! and CJK 。？！ always; "." only before whitespace/end (keeps 3.5, Node.js).
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[?!。？！])\s*|(?<=\.)\s+")
_TERMINAL = ("?", "？", "!", "！", "。", ".")
_QUESTION_START_RE = re.compile(
    r"^(what|how|why|when|where|who|whom|whose|which|can|could|would|will|should|do|does|did|is|are|"
    r"was|were|have|has|had|tell me|explain|describe|walk me|give me|share|talk about)\b", re.I)
# CJK captions (kept so non-English captions still work): ...か / ...ですか / ...ますか / ...ください
_JA_QUESTION_END_RE = re.compile(r"(か|ですか|ますか|でしょうか|ください|教えて)[。.]?$")
SHORT_CJK_CHARS = 10      # a question shorter than this gets the previous sentence as context
SHORT_WORDS = 4


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split(normalize_text(text)) if s and s.strip()]


def is_question(sentence: str) -> bool:
    s = sentence.strip()
    return s.endswith(("?", "？")) or bool(_QUESTION_START_RE.match(s) or _JA_QUESTION_END_RE.search(s))


def is_short(sentence: str) -> bool:
    if _CJK_RE.search(sentence):
        return len(_CJK_RE.findall(sentence)) < SHORT_CJK_CHARS
    return len(sentence.split()) < SHORT_WORDS


def is_complete(sentence: str) -> bool:
    return sentence.rstrip().endswith(_TERMINAL)


def _limit(parts: list[str], max_chars: int) -> str:
    """Join, dropping leading context first; a single over-long sentence keeps its end."""
    while len(parts) > 1 and len(" ".join(parts)) > max_chars:
        parts = parts[1:]
    text = " ".join(parts)
    if len(text) > max_chars:
        text = "…" + text[-(max_chars - 1):]
    return text


def extract_latest_question(text: str, max_chars: int = 240) -> str:
    """The most recent question in ``text``, with a little context only when needed.

    1. If the captions end with an unfinished sentence that is not filler, the
       interviewer is still asking: send it together with the sentence before it.
    2. Otherwise pick the last sentence that is a question (ends in "?" or looks like one:
       "How do you…", "Tell me about…"; CJK endings such as "…ですか" also count), else the last one.
    3. A very short pick ("Since when?") gets the sentence before it.
    """
    sentences = split_sentences(text)
    if not sentences:
        return normalize_text(text)[-max_chars:]
    last = sentences[-1]
    if not is_complete(last) and not is_short(last) and len(sentences) > 1:
        return _limit([sentences[-2], last], max_chars)
    # Latest question-like sentence. A misheard "?" fragment ("The API part?") must not win over
    # a later "Tell me about your testing strategy." (seen in a real call).
    idx = next((i for i in range(len(sentences) - 1, -1, -1) if is_question(sentences[i])),
               len(sentences) - 1)
    picked = [sentences[idx]]
    if idx > 0 and (is_short(sentences[idx]) or not is_complete(sentences[idx - 1])):
        picked.insert(0, sentences[idx - 1])  # short question, or it continues an unfinished sentence
    return _limit(picked, max_chars)
