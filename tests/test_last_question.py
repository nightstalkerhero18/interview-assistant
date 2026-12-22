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
    (REAL_JA, "いつから aiエンジニアで働いていますか？"),  # CJK captions still work
    ("Hi, hi, what's your name? Why doesn't this understands? Because.", "Why doesn't this understands?"),
    (REAL_EN, "Let's see. You know?"),  # short question gets the sentence before it
    ("Thanks for that. Tell me about a time you handled an outage.",
     "Tell me about a time you handled an outage."),
    ("Next question. Tell me about your React experience.", "Tell me about your React experience."),
    ("We use Node.js and version 3.5 here. How do you scale it?", "How do you scale it?"),
    ("Okay great. So let's move on to system design and talk about caching layers",
     "Okay great. So let's move on to system design and talk about caching layers"),
    ("", ""),
])
def test_extract_last_question(text, expected):
    assert extract_last_question(text) == expected


def test_split_keeps_decimals_and_dotted_names():
    assert split_sentences("Node.js 3.5 works. Next?") == ["Node.js 3.5 works.", "Next?"]


REAL_STYLE_EN = ("Good morning. Please introduce yourself. Sure, my name is Alex. I'm from Vietnam. "
                 "Since when? In the AI business. As an AI engineer. Have you. Been working? "
                 "Since when have you been working as an AI engineer?")


def test_build_question_last_sentence_only(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([CaptionBlock(REAL_STYLE_EN, "You")])
    q = buf.build_question(2, ["You"], last_sentence_only=True)
    assert q.text == "Since when have you been working as an AI engineer?"
    assert q.context == "" and REAL_STYLE_EN[:20] in q.full_text
    msg = build_chatgpt_question(q)
    assert msg.splitlines() == [
        "Interviewer's latest question (live Google Meet captions; may contain transcription errors):",
        "Since when have you been working as an AI engineer?",
        "Answer the interviewer's latest question now, following the interview instructions I gave earlier "
        "in this chat (tone, structure, the length for this type of question, and the coding or system "
        "design format when it applies). Start with the answer itself, ready to read aloud, and use only "
        "my real experience from my resume. If the captions also include questions I already answered "
        "above, answer only the newest one.",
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
    assert (old.answer_target, old.send_mode, old.ocr_language, old.save_transcript) == \
        ("chatgpt", "screen_lines", "en-US", False)
    # after migration the user's own choices are kept
    kept = Settings.from_dict({"settings_version": 6, "answer_target": "api", "send_mode": "paragraphs"})
    assert (kept.answer_target, kept.send_mode) == ("api", "paragraphs")
    # a version-4 user on "all page captions" moves to the faster last-sentences mode
    v4 = Settings.from_dict({"settings_version": 4, "send_mode": "page_captions"})
    assert (v4.send_mode, v4.screen_line_count) == ("screen_lines", 3)
    v5 = Settings.from_dict({"settings_version": 5, "send_mode": "last_sentences"})
    assert v5.send_mode == "screen_lines"
    # an edited answer style is always kept
    assert Settings.from_dict({"settings_version": 6, "answer_style": "mine"}).answer_style == "mine"


def test_settings_migrate_japanese_setup_to_english():
    from app.config.settings import (_EN_ANSWER_STYLE_V8, _JA_ANSWER_STYLE_V6, _JA_ANSWER_STYLE_V7,
                                     DEFAULT_ANSWER_STYLE, SETTINGS_VERSION, Settings)
    # v8: a saved Japanese setup (unedited style, ja-JP OCR, furigana on) becomes English
    v7 = Settings.from_dict({"settings_version": 7, "ocr_language": "ja-JP", "answer_style": _JA_ANSWER_STYLE_V7,
                             "furigana": True, "furigana_style": "above"})
    assert (v7.ocr_language, v7.answer_style, v7.settings_version) == ("en-US", DEFAULT_ANSWER_STYLE, SETTINGS_VERSION)
    assert not hasattr(v7, "furigana") and "furigana" not in v7.to_dict()
    assert "natural human speech" in DEFAULT_ANSWER_STYLE and "Japanese" not in DEFAULT_ANSWER_STYLE
    # v9: the first English default (v8) becomes the detailed live-interview style; edited text is kept
    assert Settings.from_dict({"settings_version": 8, "answer_style": _EN_ANSWER_STYLE_V8}).answer_style \
        == DEFAULT_ANSWER_STYLE
    assert Settings.from_dict({"settings_version": 8, "answer_style": "mine"}).answer_style == "mine"
    # the even older Japanese default (before v7) too
    assert Settings.from_dict({"settings_version": 6, "answer_style": _JA_ANSWER_STYLE_V6}).answer_style \
        == DEFAULT_ANSWER_STYLE
    # a Japanese answer style the user edited is kept
    edited = _JA_ANSWER_STYLE_V7 + "\n- Mention Kubernetes."
    assert Settings.from_dict({"settings_version": 7, "answer_style": edited}).answer_style == edited
    # once migrated, a language the user picks again is kept
    assert Settings.from_dict({"settings_version": 8, "ocr_language": "ja-JP"}).ocr_language == "ja-JP"
