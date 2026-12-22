"""Last N on-screen caption lines (Ctrl+Enter default)."""
from app.capture.accessibility_capture import AxNode, CT_Group, CT_Text, parse_caption_region
from app.capture.caption_buffer import CaptionBlock as B
from app.capture.screen_lines import (estimate_lines, label_lines, merge_line_rects,
                                      screen_lines_question)


def test_merge_line_rects_one_rect_per_row():
    # two spans on the first row, then a second row; empty rects ignored
    flat = [10, 100, 50, 26, 60, 101, 80, 25, 10, 130, 120, 26, 0, 0, 0, 0]
    assert merge_line_rects(flat) == [(10, 100, 130, 26), (10, 130, 120, 26)]


def test_label_lines_cuts_text_and_drops_name_rows():
    # as Chrome's text range reads Meet's caption area; starts found by hit-testing each row
    full = "Sarah\nThank you. Tell me about your experience.\nPriya\nThanks for joining. Can you explain it?"
    starts = [full.index("Thank you"), full.index("Tell"), full.index("Priya"), full.index("Thanks"),
              full.index("Can")]
    lines = label_lines(full, starts, ["Sarah", "Priya"])
    assert lines == [("Sarah", "Thank you. "), ("Sarah", "Tell me about your experience."),
                     ("Priya", "Thanks for joining. "), ("Priya", "Can you explain it?")]
    # a row that starts mid-block still gets the speaker named above it
    assert label_lines(full, [full.index("Tell")], ["Sarah", "Priya"])[0] == ("Sarah", "Tell me about your experience.")


def test_question_from_last_lines_joins_rows_of_one_speaker():
    lines = [("Sarah", "Thank you. Tell me about your "), ("Sarah", "experience. How many years have "),
             ("Sarah", "you worked there?"), ("You", "Yes, "), ("You", "five years.")]
    q = screen_lines_question(lines, 3)
    assert q.text == "Sarah: you worked there?\nYou: Yes, five years."
    assert screen_lines_question(lines, 2).text == "You: Yes, five years."
    assert screen_lines_question(lines[:3], 2).text == "Sarah: experience. How many years have you worked there?"
    assert screen_lines_question([], 3) is None
    assert screen_lines_question([(None, "Live caption text")], 3).text == "Live caption text"


def test_estimate_lines_wraps_by_width():
    lines = estimate_lines([B("あ" * 50, "Sarah")], line_width=20)  # CJK: one character per column
    assert [len(t) for _, t in lines] == [20, 20, 10] and lines[0][0] == "Sarah"
    eng = estimate_lines([B("one two three four five six", None)], line_width=5)  # 10 Latin chars per line
    assert "".join(t for _, t in eng) == "one two three four five six"
    assert all(len(t) <= 10 for _, t in eng)
    assert eng[0][1] == "one two "  # broken between words


def test_japanese_speaker_name_is_recognised():
    # real Meet layout: [name group, text group] per block
    def block(name, text):
        return AxNode(CT_Group, children=[AxNode(CT_Group, children=[AxNode(CT_Text, name)]),
                                          AxNode(CT_Group, children=[AxNode(CT_Text, text)])])
    region = AxNode(CT_Group, "Captions", children=[AxNode(CT_Group, children=[
        block("Sarah", "Tell me about your experience."), block("You", "Sure.")])])
    blocks = parse_caption_region(region, ["Captions"])
    assert [(b.speaker, b.text) for b in blocks] == [("Sarah", "Tell me about your experience."), ("You", "Sure.")]
