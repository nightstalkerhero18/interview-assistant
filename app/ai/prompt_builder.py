"""Builds the system and user prompts.

The system prompt is built once per context change and cached. It is placed
first and kept byte-identical between requests so OpenAI's automatic prompt
caching can reuse it (lower latency for long resumes / job descriptions).
"""
from __future__ import annotations

from app.ai.context_manager import InterviewContext
from app.capture.caption_buffer import CapturedQuestion

LENGTH_GUIDE = {
    "short": ("15–30 seconds spoken (about 40–75 words)",
              "2–3 sentences", "2–3 short bullets"),
    "standard": ("45–75 seconds spoken (about 110–190 words, excluding bullets)",
                 "5–7 sentences", "3–6 bullets"),
    "detailed": ("90–120 seconds spoken (about 220–300 words, excluding bullets)",
                 "7–10 sentences", "5–8 bullets"),
}

MAX_OUTPUT_TOKENS = {"short": 350, "standard": 700, "detailed": 1100}

BASE_RULES = """You help a senior software engineer during a live technical job interview.
You receive the interviewer's latest words, transcribed from live captions. Captions can contain
recognition errors, missing punctuation and fragments; infer the intended question.

Answer format (Markdown, exactly these parts, no preamble):
**<Key technical term or concept, 2–6 words>**

<One sentence that directly answers the question.>

<Conversational explanation: {sentences}. Natural spoken English in first person, short simple
sentences that are comfortable to read aloud. No clichés ("Great question", "I'm passionate"),
no corporate filler, no overly formal wording.>

**Technical depth**
- <{bullets} covering the concrete tools, architecture, workflow, trade-offs, failure modes and
  how to measure or verify. Be specific: name real APIs, metrics, commands and patterns.>

Rules:
- Target length: {length}.
- Be technically precise. If something depends on context, say what it depends on in one clause.
- When talking about past experience, use ONLY employers, projects, technologies and results that
  appear in the candidate resume or project context below. Never invent employers, titles, metrics
  or accomplishments. If the resume has nothing relevant, answer from general expertise and say
  "In a project like this I would..." instead of claiming experience.
- If the caption text is not a question (small talk, statement), give a short natural reply or a
  clarifying question the candidate could ask, still in the same format.
- If the question is behavioral (tell me about a time...), use a compact STAR structure grounded in
  the resume.
- Never mention that you are an AI or that the text came from captions."""


def build_system_prompt(ctx: InterviewContext, answer_mode: str = "standard") -> str:
    length, sentences, bullets = LENGTH_GUIDE.get(answer_mode, LENGTH_GUIDE["standard"])
    parts = [BASE_RULES.format(length=length, sentences=sentences, bullets=bullets)]
    profile = []
    if ctx.company:
        profile.append(f"Target company: {ctx.company}")
    if ctx.industry:
        profile.append(f"Industry: {ctx.industry}")
    if ctx.tech_stack:
        profile.append(f"Required tech stack: {ctx.tech_stack}")
    if profile:
        parts.append("## Interview\n" + "\n".join(profile))
        parts.append("Prefer examples and tools that fit this company, industry and stack when they are relevant.")
    if ctx.job_description:
        parts.append("## Job description\n" + ctx.job_description)
    if ctx.resume:
        parts.append("## Candidate resume (the only source of truth for past experience)\n" + ctx.resume)
    else:
        parts.append("## Candidate resume\nNot provided. Do not claim any specific past employer or project.")
    if ctx.extra:
        parts.append("## Additional verified project context\n" + ctx.extra)
    return "\n\n".join(parts)


def build_user_prompt(question: CapturedQuestion, self_names: tuple[str, ...] = ("You",)) -> str:
    lines = []
    if question.context:
        lines.append("Earlier in the conversation (for context only):\n" + question.context)
    lines.append("Interviewer's latest words (live captions):\n" + question.text)
    lines.append("Write the answer the candidate should say now.")
    return "\n\n".join(lines)


class PromptCache:
    """Caches the system prompt by context fingerprint + answer mode."""

    def __init__(self) -> None:
        self._key: tuple[str, str] | None = None
        self._prompt = ""

    def get(self, ctx: InterviewContext, answer_mode: str) -> str:
        key = (ctx.fingerprint(), answer_mode)
        if key != self._key:
            self._prompt = build_system_prompt(ctx, answer_mode)
            self._key = key
        return self._prompt


# ---------------------------------------------------------------- ChatGPT app
CHATGPT_QUESTION_HEADER = ("Interviewer's latest question (live Google Meet captions; "
                           "may contain transcription errors):")
CHATGPT_QUESTION_INSTRUCTION = (
    "Answer the interviewer's latest question right away: start with the answer itself (no preamble, "
    "no headings), in 3-5 short sentences of natural, professional, conversational Japanese, ready to "
    "speak aloud. Do not repeat answers to earlier questions.")


FURIGANA_STYLES = ("above", "parentheses")
FURIGANA_INSTRUCTIONS = {
    # ChatGPT renders inline LaTeX with KaTeX; \overset puts the tiny reading above the word
    # (checked with KaTeX 0.16: renders like printed furigana at about half size).
    "above": (
        "Add furigana above the kanji: write every word that contains kanji as inline LaTeX "
        r"\(\overset{\tiny\text{reading}}{\text{word}}\) with the reading in hiragana, e.g. "
        r"\(\overset{\tiny\text{けいけん}}{\text{経験}}\)を\(\overset{\tiny\text{い}}{\text{活}}\)かして. "
        r"Use exactly the \( \) delimiters; keep all other text as plain text."),
    "parentheses": (
        "Add furigana: right after every word that contains kanji, write its reading in hiragana in "
        "full-width parentheses, e.g. 経験（けいけん）、設計（せっけい）、開発（かいはつ）."),
}


def furigana_instruction(style: str = "above") -> str:
    return FURIGANA_INSTRUCTIONS.get(style, FURIGANA_INSTRUCTIONS["above"])


def with_furigana(message: str, style: str = "above") -> str:
    """The message with the furigana request as its last line."""
    return f"{message}\n{furigana_instruction(style)}"


def build_chatgpt_primer(ctx: InterviewContext, answer_style: str) -> str:
    """One-time setup message for the interview conversation: answer style + resume/JD."""
    parts = ["I am in a live job interview (Japanese IT company). I will paste the interviewer's "
             "latest question from live captions. For each one, write the answer I should say.",
             "## Answer style\n" + answer_style.strip()]
    profile = [f"{label}: {value}" for label, value in (("Company", ctx.company), ("Industry", ctx.industry),
                                                        ("Required tech stack", ctx.tech_stack)) if value]
    if profile:
        parts.append("## Interview\n" + "\n".join(profile))
    if ctx.job_description:
        parts.append("## Job description\n" + ctx.job_description)
    if ctx.resume:
        parts.append("## My resume (the only source of truth for my experience)\n" + ctx.resume)
    if ctx.extra:
        parts.append("## Additional verified project context\n" + ctx.extra)
    parts.append('Reply only with "Ready" to this message.')
    return "\n\n".join(parts)


LIVE_CAPTIONS_NOTE = ("Windows Live Captions (on-device speech recognition of the meeting audio; "
                      "may contain transcription errors; no speaker names)")


def build_chatgpt_question(question: CapturedQuestion, self_names: tuple[str, ...] = ("You",),
                           recent_seconds: int | None = None, page_captions: bool = False,
                           live_captions: bool = False, last_sentences: int = 0,
                           screen_lines: int = 0) -> str:
    """Per-question message in the agreed format.

    ``page_captions``: everything in Meet's caption area; ``recent_seconds``: captions of that window;
    ``last_sentences``: only the last N caption sentences; ``screen_lines``: the last N caption
    lines as shown on screen.
    """
    if screen_lines:
        source = LIVE_CAPTIONS_NOTE if live_captions else "Google Meet live captions; may contain transcription errors"
        header = f"The last {screen_lines} caption lines on screen ({source}):"
        return f"{header}\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
    if last_sentences:
        source = LIVE_CAPTIONS_NOTE if live_captions else "Google Meet live captions; may contain transcription errors"
        header = f"The last {last_sentences} caption sentences ({source}):"
        return f"{header}\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
    if live_captions:
        what = (f"Captions from the last {recent_seconds} seconds" if recent_seconds
                else "Captions currently shown")
        if page_captions or recent_seconds:
            return f"{what} in {LIVE_CAPTIONS_NOTE}:\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
        return (f"Interviewer's latest question ({LIVE_CAPTIONS_NOTE}):\n{question.text}\n"
                f"{CHATGPT_QUESTION_INSTRUCTION}")
    if page_captions:
        header = ("All captions currently shown on the Google Meet page "
                  "(live captions; may contain transcription errors):")
        return f"{header}\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
    if recent_seconds:
        header = (f"Original Google Meet captions from the last {recent_seconds} seconds "
                  "(live captions; may contain transcription errors):")
        return f"{header}\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
    return f"{CHATGPT_QUESTION_HEADER}\n{question.text}\n{CHATGPT_QUESTION_INSTRUCTION}"
