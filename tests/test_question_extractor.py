"""Spec section 5: latest-question extraction."""
from app.processing.question_extractor import extract_latest_question

SPEC_CAPTIONS = ["Please introduce yourself.", "What is my name?", "Okay, that's fine.",
                 "As a full-stack engineer", "how many years have you worked?"]


def test_spec_example_keeps_incomplete_fragment_as_context():
    # Meet renders these as separate text pieces in one block; the fragment has no period.
    q = extract_latest_question(" ".join(SPEC_CAPTIONS))
    assert q == "As a full-stack engineer how many years have you worked?"
    assert "introduce" not in q and "name" not in q  # older questions are not sent


def test_does_not_invent_words():
    q = extract_latest_question(" ".join(SPEC_CAPTIONS))
    assert all(word in " ".join(SPEC_CAPTIONS).split() for word in q.split())


def test_question_still_being_asked():
    q = extract_latest_question("How many years have you worked? Three years. So, about improving React performance")
    assert q == "Three years. So, about improving React performance"


def test_max_chars_drops_context_first():
    long_ctx = "This is a very long introduction before the actual question. " * 3
    q = extract_latest_question(long_ctx + " Since when?", max_chars=30)
    assert q.endswith("Since when?") and len(q) <= 30


def test_explanation_without_question_returns_last_sentence():
    q = extract_latest_question("Our company runs an e-commerce site. We mainly use React and Go.")
    assert q == "We mainly use React and Go."


def test_later_request_beats_earlier_question_mark_fragment():
    """Real call: a misheard "?" fragment was sent instead of the request that followed it."""
    q = extract_latest_question("Please introduce yourself. What time is it? Your? The API part? "
                                "Tell me about your testing strategy.")
    assert q == "Tell me about your testing strategy."


def test_cjk_captions_still_work():
    """Japanese captions (no spaces, 。？ punctuation, ...ですか endings) are still parsed."""
    captions = ["あなたの自己紹介してください。", "私の名前は何ですか？", "はい、結構です。",
                "あなたはフルスタックエンジニアで", "何年ぐらい働いていますか？"]
    q = extract_latest_question(" ".join(captions))
    assert q == "あなたはフルスタックエンジニアで 何年ぐらい働いていますか？"
    assert extract_latest_question("あなたの？ 愛知加圧の？ 経験について教えてください。") == "経験について教えてください。"
