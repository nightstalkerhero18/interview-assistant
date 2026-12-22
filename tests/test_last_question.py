"""Last-question extraction, using captions recorded in real Google Meet calls."""
import pytest

from app.ai.prompt_builder import build_chatgpt_question
from app.capture.caption_buffer import CaptionBlock, CaptionBuffer, extract_last_question, split_sentences

REAL_JA = ("はい。おはようございます。あなたの自己紹介をしてください。はい、人口めいと申します。ベトナム出身で。"
           "今年31歳です。と2020年に。 独立し、現在までフリーランスとして。 活動を行ってします。 はい、そうです。 "
           "少し。 個人的な。 質問ですが、日本に京都思った。 きっかけや。 何だったんですか？ では、あなた。 "
           "いつから？ ai事業で。 aiエンジニアで。 働。 いてきますか？ いつから aiエンジニアで働いていますか？")
REAL_EN = ("Hi, hi. What's your name? F*** off. Equations. Hi, Google! Hi, how are you? What's your name? "
           "Thank you. No. Let's see. You know? It. More.")


@pytest.mark.parametrize("text,expected", [
    (REAL_JA, "いつから aiエンジニアで働いていますか？"),
    ("Hi, hi, what's your name? Why doesn't this understands? Because.", "Why doesn't this understands?"),
    (REAL_EN, "Let's see. You know?"),  # short question gets the sentence before it
    ("Thanks for that. Tell me about a time you handled an outage.",
     "Tell me about a time you handled an outage."),
    ("では次の質問です。 Reactの経験について教えてください。", "Reactの経験について教えてください。"),
    ("We use Node.js and version 3.5 here. How do you scale it?", "How do you scale it?"),
    ("Okay great. So let's move on to system design and talk about caching layers",
     "Okay great. So let's move on to system design and talk about caching layers"),
    ("", ""),
])
def test_extract_last_question(text, expected):
    assert extract_last_question(text) == expected


def test_split_keeps_decimals_and_dotted_names():
    assert split_sentences("Node.js 3.5 works. Next?") == ["Node.js 3.5 works.", "Next?"]


def test_build_question_last_sentence_only(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([CaptionBlock(REAL_JA, "You")])
    q = buf.build_question(2, ["You"], last_sentence_only=True)
    assert q.text == "いつから aiエンジニアで働いていますか？"
    assert q.context == "" and REAL_JA[:10] in q.full_text
    msg = build_chatgpt_question(q)
    assert msg.splitlines() == [
        "Interviewer's latest question (live Google Meet captions; may contain transcription errors):",
        "いつから aiエンジニアで働いていますか？",
        "Answer the interviewer's latest question right away: start with the answer itself (no preamble, "
        "no headings), in 3-5 short sentences of natural, professional, conversational Japanese, ready to "
        "speak aloud. Do not repeat answers to earlier questions.",
    ]


def test_paragraph_mode_unchanged(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([CaptionBlock("Hi there. How do you scale Postgres?", "Jane")])
    assert buf.build_question(2, ["You"]).text == "Jane: Hi there. How do you scale Postgres?"


def test_latest_question_can_come_from_my_own_captions(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([CaptionBlock("Tell me about your last project.", "Priya")])
    clock.advance(1)
    buf.update([CaptionBlock("Tell me about your last project.", "Priya"),
                CaptionBlock("Sure. Do you mean my most recent client work?", "You")])
    # default selection skips "You"
    assert buf.build_question(2, ["You"], last_sentence_only=True).text == "Tell me about your last project."
    # from anyone: my own newest question is used
    q = buf.build_question(2, (), last_sentence_only=True)
    assert q.text == "Do you mean my most recent client work?"


def test_settings_migrate_to_spec_defaults():
    from app.config.settings import Settings
    old = Settings.from_dict({"answer_target": "api", "ctrl_enter_sends": "raw_transcript",
                              "ocr_language": "en-US", "save_transcript": True})  # saved by an older version
    assert (old.answer_target, old.send_mode, old.ocr_language, old.save_transcript) ==         ("chatgpt", "screen_lines", "ja-JP", False)
    # after migration the user's own choices are kept
    kept = Settings.from_dict({"settings_version": 6, "answer_target": "api", "send_mode": "paragraphs"})
    assert (kept.answer_target, kept.send_mode) == ("api", "paragraphs")
    # a version-4 user on "all page captions" moves to the faster last-sentences mode
    v4 = Settings.from_dict({"settings_version": 4, "send_mode": "page_captions"})
    assert (v4.send_mode, v4.screen_line_count) == ("screen_lines", 3)
    v5 = Settings.from_dict({"settings_version": 5, "send_mode": "last_sentences"})
    assert v5.send_mode == "screen_lines"
    # v7: the unedited old answer style becomes the shorter one; an edited style is kept
    from app.config.settings import _OLD_ANSWER_STYLE, DEFAULT_ANSWER_STYLE
    assert Settings.from_dict({"settings_version": 6, "answer_style": _OLD_ANSWER_STYLE}).answer_style \
        == DEFAULT_ANSWER_STYLE
    assert Settings.from_dict({"settings_version": 6, "answer_style": "mine"}).answer_style == "mine"
