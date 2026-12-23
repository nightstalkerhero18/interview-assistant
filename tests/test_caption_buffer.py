import pytest

from app.capture.caption_buffer import CaptionBlock as B
from app.capture.caption_buffer import CaptionBuffer, merge_words


def words(s):
    return s.split()


# ------------------------------------------------------------ merge_words
def test_merge_growth():
    assert merge_words(words("Can you explain"), words("Can you explain how React")) == words("Can you explain how React")


def test_merge_identical_and_subset():
    old = words("Can you explain how React memoization works?")
    assert merge_words(old, old) == old
    assert merge_words(old, words("how React memoization")) == old


def test_merge_revision_of_tail():
    old = words("can you explain how react memo is")
    new = words("can you explain how react memoization works")
    assert merge_words(old, new) == new


def test_merge_revision_of_first_word_keeps_new_version():
    old = words("can you explain how react memoization works")
    new = words("could you explain how react memoization works and why")
    assert merge_words(old, new) == new


def test_merge_scrolled_window():
    old = words("w1 w2 w3 w4 w5 w6 w7 w8 w9 w10")
    new = words("w7 w8 w9 w10 w11 w12")
    assert merge_words(old, new) == words("w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 w11 w12")


def test_merge_unrelated_returns_none():
    assert merge_words(words("tell me about kubernetes operators"), words("what is your salary expectation")) is None


# ------------------------------------------------------------ buffer
def test_incremental_updates_make_one_paragraph(clock):
    buf = CaptionBuffer(clock=clock)
    for text in ["Can you explain", "Can you explain how React", "Can you explain how React memoization works?"]:
        buf.update([B(text, "Jane")])
        clock.advance(0.3)
    paras = buf.paragraphs()
    assert len(paras) == 1
    assert paras[0].text == "Can you explain how React memoization works?"
    assert paras[0].speaker == "Jane"


def test_repeated_snapshots_do_not_duplicate(clock):
    buf = CaptionBuffer(clock=clock)
    snap = [B("Hello there.", "Jane"), B("Hi, thanks for having me.", "You")]
    for _ in range(20):
        buf.update(snap)
        clock.advance(0.25)
    assert [p.text for p in buf.paragraphs()] == ["Hello there.", "Hi, thanks for having me."]


def test_speaker_change_creates_new_paragraph_and_finalizes_previous(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("What is a closure?", "Jane")])
    clock.advance(0.3)
    buf.update([B("What is a closure?", "Jane"), B("A closure captures", "You")])
    paras = buf.paragraphs()
    assert [p.speaker for p in paras] == ["Jane", "You"]
    assert paras[0].finalized and not paras[1].finalized


def test_no_mixing_between_speakers_with_same_words(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Okay sounds good", "Jane")])
    clock.advance(0.3)
    buf.update([B("Okay sounds good", "Jane"), B("Okay sounds good to me", "You")])
    paras = buf.paragraphs()
    assert len(paras) == 2
    assert paras[1].speaker == "You"


def test_silence_finalizes_paragraph(clock):
    buf = CaptionBuffer(finalize_after_s=1.5, clock=clock)
    buf.update([B("How do you scale Postgres", "Jane")])
    assert not buf.paragraphs()[0].finalized
    clock.advance(2.0)
    buf.tick()
    assert buf.paragraphs()[0].finalized


def test_pause_mid_question_then_continue_same_block(clock):
    buf = CaptionBuffer(finalize_after_s=1.0, clock=clock)
    buf.update([B("How would you design", "Jane")])
    clock.advance(2.5)
    buf.tick()
    buf.update([B("How would you design a rate limiter for an API?", "Jane")])
    paras = buf.paragraphs()
    assert len(paras) == 1
    assert paras[0].text.endswith("rate limiter for an API?")
    assert not paras[0].finalized


def test_rolling_buffer_limit(clock):
    buf = CaptionBuffer(max_paragraphs=5, clock=clock)
    for i in range(12):
        spk = "Jane" if i % 2 == 0 else "You"
        buf.update([B(f"unique sentence number {i} about topic {i * 7}", spk)])
        clock.advance(0.5)
    paras = buf.paragraphs()
    assert len(paras) == 5
    assert paras[-1].text.startswith("unique sentence number 11")


def test_unknown_speaker_is_not_invented(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("explain event sourcing")])
    assert buf.paragraphs()[0].speaker is None
    q = buf.build_question()
    assert q.text == "explain event sourcing"
    assert q.speakers == []


def test_ocr_noise_duplicates_absorbed(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("What is the difference between TCP and UDP?")])
    clock.advance(0.3)
    buf.update([B("What is the diference between TCP and UDP?")])  # OCR misread
    clock.advance(0.3)
    buf.update([B("What is the difference between TCP and UDP?")])
    assert len(buf.paragraphs()) == 1


# ------------------------------------------------------------ question extraction
def _conversation(clock):
    buf = CaptionBuffer(clock=clock)
    seq = [
        [B("Thanks for joining.", "Jane")],
        [B("Thanks for joining.", "Jane"), B("Happy to be here.", "You")],
        [B("Happy to be here.", "You"), B("Let's talk about React.", "Jane")],
    ]
    for snap in seq:
        buf.update(snap)
        clock.advance(2.0)
        buf.tick()
    # Jane continues in a new block after a pause
    buf.update([B("Let's talk about React.", "Jane"), B("How does memoization work?", "Jane")])
    return buf


def test_latest_two_paragraphs_from_interviewer(clock):
    buf = _conversation(clock)
    q = buf.build_question(2, ["You"])
    assert q.text == "Jane: Let's talk about React. How does memoization work?"
    assert [p.speaker for p in q.paragraphs] == ["Jane", "Jane"]


def test_own_answer_is_a_question_boundary(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("What is Kafka?", "Jane")])
    clock.advance(0.5)
    buf.update([B("What is Kafka?", "Jane"), B("Kafka is a distributed log.", "You")])
    clock.advance(0.5)
    buf.update([B("Kafka is a distributed log.", "You"), B("And how do consumer groups work?", "Jane")])
    q = buf.build_question(2, ["You"])
    assert q.text == "Jane: And how do consumer groups work?"
    assert "Kafka is a distributed log." in q.context


def test_multiple_interviewers_are_labelled(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("I'm curious about your AWS work.", "Jane")])
    clock.advance(0.5)
    buf.update([B("I'm curious about your AWS work.", "Jane"), B("Specifically Lambda cold starts.", "Raj")])
    q = buf.build_question(2, ["You"])
    assert q.text == "Jane: I'm curious about your AWS work.\nRaj: Specifically Lambda cold starts."
    assert q.speakers == ["Jane", "Raj"]


def test_question_includes_in_progress_paragraph(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Describe a time you", "Jane")])
    clock.advance(0.2)
    buf.update([B("Describe a time you handled an outage", "Jane")])
    q = buf.build_question(2, ["You"])
    assert q.text.endswith("Describe a time you handled an outage")


def test_question_dedupes_repeated_fragments(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("How do you handle retries", "Jane")])
    clock.advance(3)
    buf.tick()
    # Unknown-speaker duplicate (e.g. OCR without names) must not be repeated in the question
    buf.update([B("How do you handle retries")])
    q = buf.build_question(2, ["You"])
    assert q.text.count("How do you handle retries") == 1


def test_empty_buffer_returns_none():
    assert CaptionBuffer().build_question() is None


def test_only_self_paragraphs_still_returns_something(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Let me share my screen", "You")])
    q = buf.build_question(2, ["You"])
    assert q is not None and "share my screen" in q.text


def test_recent_captions_window_inside_one_long_block(clock):
    """Meet keeps a monologue in one block; only the part spoken in the window is sent."""
    buf = CaptionBuffer(clock=clock)
    text = ""
    for part in ["Yes.", "Nice to meet you.", "How old am I?", "Please introduce yourself.",
                 "Your?", "The API part?", "Tell me about your experience."]:
        text = (text + " " + part).strip()
        buf.update([B(text, "You")])
        clock.advance(10)          # one sentence every 10 s
    # last words at t=60; window = 30 s before them (t >= 30)
    q = buf.build_recent_question(30)
    assert q.text == "You: Please introduce yourself. Your? The API part? Tell me about your experience."
    assert "Nice to meet" not in q.text and "How old" not in q.text


def test_recent_captions_keeps_speakers_and_order(clock):
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Old question from long ago?", "Priya")])
    clock.advance(60)
    buf.update([B("Old question from long ago?", "Priya"), B("My answer.", "You")])
    clock.advance(5)
    buf.update([B("My answer.", "You"), B("Next question?", "Priya")])
    q = buf.build_recent_question(30)
    assert q.text.splitlines() == ["You: My answer.", "Priya: Next question?"]


def test_recent_captions_empty():
    assert CaptionBuffer().build_recent_question(30) is None


def test_recent_window_ends_at_last_caption_words_not_at_key_press(clock):
    """Real call: pressing after a pause > 30 s returned nothing."""
    buf = CaptionBuffer(clock=clock)
    buf.update([B("Please introduce yourself.", "Sarah")])
    clock.advance(45)               # silence: the candidate thinks, then presses Ctrl+Enter
    q = buf.build_recent_question(30)
    assert q is not None and q.text == "Sarah: Please introduce yourself."


def test_page_captions_question_formats_and_limits():
    from app.capture.caption_buffer import page_captions_question
    q = page_captions_question([B("Hello  there?", "Priya"), B("   "), B("no speaker text")])
    assert q.text == "Priya: Hello there?\nno speaker text"
    long = page_captions_question([B("x" * 50, "X")], max_chars=20)
    assert len(long.text) == 20 and long.text.startswith("…")
    assert page_captions_question([]) is None


def test_last_sentences_question_takes_newest_sentences_across_blocks():
    from app.capture.caption_buffer import last_sentences_question
    blocks = [B("First one. Second one.", "Priya"), B("Third? Fourth.", "You"), B("Fifth question?", "Priya")]
    q = last_sentences_question(blocks, 3)
    assert q.text == "You: Third? Fourth.\nPriya: Fifth question?"
    assert q.speakers == ["You", "Priya"]
    assert last_sentences_question(blocks, 1).text == "Priya: Fifth question?"
    assert last_sentences_question(blocks, 10).text.startswith("Priya: First one. Second one.")
    assert last_sentences_question([B("  ")], 3) is None
    assert last_sentences_question([], 3) is None


def test_last_sentences_question_limits_one_long_sentence():
    from app.capture.caption_buffer import last_sentences_question
    q = last_sentences_question([B("x" * 2000, "X")], 3, max_chars=100)
    assert len(q.text) == 100 and q.text.startswith("…")


# --------------------------------------------- captions left over from the previous interview
@pytest.mark.parametrize("old, new, expected", [
    ([("A", "one"), ("B", "two")], [("A", "one"), ("B", "two")], []),
    ([("A", "one"), ("B", "two")], [("B", "two"), ("A", "three")], [("A", "three")]),           # scrolled
    ([(None, "we use react and node here")], [(None, "react and node here so tell me more")],
     [(None, "so tell me more")]),                                                              # rolling block
    ([(None, "tell me about your last projet")], [(None, "tell me about your last project. Thanks.")],
     [(None, "project. Thanks.")]),                                                             # last word revised
    ([("A", "one two three four")], [("B", "hello there")], [("B", "hello there")]),            # unrelated
    ([("A", "okay"), ("B", "two")], [("C", "new"), ("A", "okay")], [("C", "new"), ("A", "okay")]),  # said again
    ([], [("A", "one")], [("A", "one")]),
])
def test_drop_seen_captions(old, new, expected):
    from app.capture.caption_buffer import drop_seen_captions
    assert drop_seen_captions(old, new) == expected


# ------------------------------------------------------------ long talks and the bookmark
@pytest.mark.parametrize("window", [30, 60, 5000])
def test_long_talk_is_kept_although_captions_scroll(clock, window):
    said = [f"word{i % 37} topic{i}" if i % 3 else "you know" for i in range(200)]
    said = " ".join(said).split()
    buf = CaptionBuffer(clock=clock)
    for i in range(2, len(said) + 1, 2):
        buf.update([B(" ".join(said[max(0, i - window):i]))])
        clock.advance(0.5)
    assert " ".join(p.text for p in buf.all_paragraphs()).split() == said


def test_words_after_a_pause_are_added_to_a_long_block(clock):
    talk = " ".join(f"word{i}" for i in range(40))
    buf = CaptionBuffer(clock=clock)
    buf.update([B(talk)])
    clock.advance(5)
    buf.tick()
    buf.update([B(talk + " why is that")])
    assert buf.paragraphs()[-1].text.endswith("word39 why is that")


@pytest.mark.parametrize("sent, now, new", [
    ("we use React the team likes React", "we use React the team likes React why React", "why React"),
    ("tell me about your last projet", "tell me about your last project", ""),           # correction only
    ("what do you like about react", "what do you like about React Native and why", "Native and why"),
    ("we have the servis", "we have a service and the question is how it scales",
     "a service and the question is how it scales"),                                      # unsure: send it
    ("okay", "okay", ""),
])
def test_bookmark_position(sent, now, new):
    from app.capture.caption_buffer import _sent_word_count
    assert " ".join(now.split()[_sent_word_count(sent.split(), now.split()):]) == new


def test_new_captions_include_what_left_the_rolling_buffer_and_are_limited(clock):
    buf = CaptionBuffer(max_paragraphs=5, clock=clock)
    for i in range(12):
        buf.update([B(f"unique sentence number {i} about topic {i * 7}", "Jane" if i % 2 == 0 else "You")])
        clock.advance(3)
    q = buf.build_new_question("chat")
    assert "number 0 about" in q.text and "number 11 about" in q.text and q.since_last is False
    short = buf.build_new_question("chat", max_chars=120)
    assert len(short.text) <= 120 and short.text.startswith("(earlier captions left out)")
    assert short.text.endswith("number 11 about topic 77")
    buf.mark_sent("chat", q.mark)
    assert buf.build_new_question("chat") is None
    assert buf.build_new_question("other chat") is not None
    buf.clear()
    assert not buf.has_marks


def test_talk_is_kept_when_its_first_words_are_rewritten(clock):
    """Seen in simulation: the talk matched an old fragment and everything after it was ignored."""
    buf = CaptionBuffer(clock=clock)
    talk = "we need reports each day because clients ask for them and latency matters a lot"
    for text in ["we", "we neat reports", "we need xreports xeach xday", "we need reports each day because", talk]:
        buf.update([B(text)])
        clock.advance(0.8)
    assert buf.paragraphs()[-1].text == talk


def test_new_sentence_starting_like_an_old_short_one_is_kept(clock):
    buf = CaptionBuffer(clock=clock)
    shown = [B("Yes.", "Jane"), B("Did you use Kafka?", "You"), B("Okay.", "Jane"), B("And why?", "You")]
    buf.update(shown)
    buf.update(shown + [B("Yes, I did use Kafka there.", "Jane")])
    assert buf.paragraphs()[-1].text == "Yes, I did use Kafka there."


# ------------------------------------------------------- blocks in screen order
def test_short_follow_up_is_kept_although_an_earlier_sentence_contains_it(clock):
    buf = CaptionBuffer(clock=clock)
    shown = [B("That is why we moved to Kafka.", "Jane"), B("Yes.", "You"), B("Why?", "Jane")]
    for n in (1, 2, 3, 3):
        buf.update(shown[:n])
        clock.advance(1)
    assert [p.text for p in buf.paragraphs()] == ["That is why we moved to Kafka.", "Yes.", "Why?"]
    buf.update(shown[1:])  # scrolled: nothing is repeated
    assert len(buf.paragraphs()) == 3


def test_same_question_asked_again_is_kept(clock):
    buf = CaptionBuffer(clock=clock)
    ask = "Can you explain that in more detail?"
    shown = [B(ask, "Jane"), B("We used a queue.", "You"), B(ask, "Jane")]
    buf.update(shown[:2])
    buf.update(shown)
    buf.update(shown)
    assert [p.text for p in buf.paragraphs()] == [ask, "We used a queue.", ask]


def test_short_question_after_captions_were_cleared(clock):
    buf = CaptionBuffer(clock=clock)
    talk = B("That is why we moved to Kafka last year.", "Jane")
    buf.update([talk])
    clock.advance(6)
    buf.tick()              # Meet cleared the captions
    buf.update([B("Why?", "Jane")])
    assert [p.text for p in buf.paragraphs()] == [talk.text, "Why?"]


def test_rewritten_first_words_leave_no_fragment(clock):
    buf = CaptionBuffer(clock=clock)
    first = B("Hello there.", "You")
    for text in ["Water", "What are", "What are your strengths?"]:
        buf.update([first, B(text, "Jane")])
        clock.advance(0.4)
    assert [p.text for p in buf.paragraphs()] == ["Hello there.", "What are your strengths?"]


# ------------------------------------------------------- fillers and cut sentences
@pytest.mark.parametrize("text, expected", [
    ("Okay.", True), ("Awesome, thank you.", True), ("Mm-hmm. Got it.", True), ("Oh, great. Okay, cool.", True),
    ("Yes.", False), ("Right.", False), ("No.", False), ("Okay?", False), ("Okay, why?", False),
    ("Great, next topic.", False),
    ("Vale, perfecto. Muchas gracias.", True), ("De acuerdo.", True), ("Sí.", False), ("Claro.", False),
    ("¿Vale", False), ("Bueno, ¿por qué?", False),
])
def test_is_filler(text, expected):
    from app.capture.caption_buffer import is_filler
    assert is_filler(text) is expected


def test_fillers_wait_for_the_next_message(clock):
    buf = CaptionBuffer(clock=clock)
    shown = [B("What is a closure?", "Jane")]
    buf.update(shown)
    buf.mark_sent("chat", buf.build_new_question("chat").mark)
    shown.append(B("Okay, awesome.", "Jane"))
    buf.update(shown)
    assert buf.build_new_question("chat") is None
    shown += [B("Thanks.", "You"), B("How does it scale?", "Jane")]
    buf.update(shown)
    assert buf.build_new_question("chat").text == "Jane: Okay, awesome.\nYou: Thanks.\nJane: How does it scale?"


@pytest.mark.parametrize("first, pause, then, expected", [
    ("We build apps. What was your role in", 2, " developing those services?",
     "What was your role in developing those services?"),               # cut in the middle: whole sentence
    ("We build apps. What was your role?", 2, " Take your time.", "Take your time."),       # it was finished
    ("We build apps. What was your role", 8, " I led the team.", "I led the team."),         # long pause
])
def test_sentence_cut_by_the_bookmark(clock, first, pause, then, expected):
    buf = CaptionBuffer(clock=clock)
    buf.update([B(first)])
    buf.mark_sent("chat", buf.build_new_question("chat").mark)
    clock.advance(pause)
    buf.update([B(first + then)])
    assert buf.build_new_question("chat").text == expected


def test_interview_that_switches_to_spanish(clock):
    buf = CaptionBuffer(clock=clock)
    shown = [B("Great. Let's continue in Spanish.", "Sarah")]
    buf.update(shown)
    buf.mark_sent("chat", buf.build_new_question("chat").mark)
    clock.advance(6)
    shown.append(B("¿Cuál fue tu función en ese proyecto? ¿Y por qué?", "Sarah"))
    buf.update(shown)
    assert buf.build_new_question("chat").text == "Sarah: ¿Cuál fue tu función en ese proyecto? ¿Y por qué?"
