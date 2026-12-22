"""Spec section 5: latest-question extraction."""
from app.processing.question_extractor import extract_latest_question

SPEC_CAPTIONS = ["あなたの自己紹介してください。", "私の名前は何ですか？", "はい、結構です。",
                 "あなたはフルスタックエンジニアで", "何年ぐらい働いていますか？"]


def test_spec_example_keeps_incomplete_fragment_as_context():
    # Meet renders these as separate text pieces in one block; the fragment has no period.
    q = extract_latest_question(" ".join(SPEC_CAPTIONS))
    assert q == "あなたはフルスタックエンジニアで 何年ぐらい働いていますか？"
    assert "自己紹介" not in q and "名前" not in q  # older questions are not sent


def test_does_not_invent_words():
    q = extract_latest_question(" ".join(SPEC_CAPTIONS))
    assert all(ch in "".join(SPEC_CAPTIONS) + " " for ch in q)


def test_question_still_being_asked():
    q = extract_latest_question("何年ぐらい働いていますか？ 3年です。 では、Reactのパフォーマンス改善について")
    assert q == "3年です。 では、Reactのパフォーマンス改善について"


def test_max_chars_drops_context_first():
    long_ctx = "これはとても長い前置きの説明の文章です。" * 3
    q = extract_latest_question(long_ctx + " いつから？", max_chars=30)
    assert q.endswith("いつから？") and len(q) <= 30


def test_explanation_without_question_returns_last_sentence():
    q = extract_latest_question("弊社はECサイトを運営しています。 主にReactとGoを使っています。")
    assert q == "主にReactとGoを使っています。"


def test_later_request_beats_earlier_question_mark_fragment():
    """Real call: 「愛知加圧の？」 was sent instead of 「経験について教えてください。」."""
    q = extract_latest_question("あなたの自己紹介してください。 今何時で？ す。 あなたの？ 愛知加圧の？ 経験について教えてください。")
    assert q == "経験について教えてください。"
