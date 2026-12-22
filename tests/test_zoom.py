import pytest

from app.capture.accessibility_capture import CT_Group, CT_Text, AxNode, parse_caption_region
from app.capture.caption_buffer import CaptionBlock, CaptionBuffer, split_inline_speaker
from app.capture.chrome_detector import meeting_platform
from app.capture.ocr_capture import lines_to_blocks


@pytest.mark.parametrize("title,platform", [
    ("Zoom Meeting - Google Chrome", "zoom"),
    ("Zoom Workplace - Google Chrome", "zoom"),
    ("Zoom - Google Chrome", "zoom"),
    ("Meet - abc-defg-hij - Google Chrome", "meet"),
    ("Zoomies the dog - YouTube - Google Chrome", None),
    ("ChatGPT - Google Chrome", None),
])
def test_platform_from_title(title, platform):
    assert meeting_platform(title) == platform


@pytest.mark.parametrize("text,expected", [
    ("Jane Doe: How would you shard this?", ("Jane Doe", "How would you shard this?")),
    ("You: I would use consistent hashing", ("You", "I would use consistent hashing")),
    ("so the ratio: about ten to one", (None, "so the ratio: about ten to one")),
    ("Jane Doe:", (None, "Jane Doe:")),
])
def test_split_inline_speaker(text, expected):
    assert split_inline_speaker(text) == expected


def test_zoom_subtitle_box_without_names():
    box = AxNode(CT_Group, "", "live-transcription-subtitle__box",
                 [AxNode(CT_Text, "can you walk me through"), AxNode(CT_Text, "your last system design")])
    assert parse_caption_region(box) == [CaptionBlock("can you walk me through your last system design", None)]


def test_zoom_subtitle_with_inline_speaker():
    box = AxNode(CT_Group, "", "live-transcription-subtitle__box",
                 [AxNode(CT_Group, "", "live-transcription-subtitle__item", [AxNode(CT_Text, "Raj Patel: What is a WAL?")])])
    assert parse_caption_region(box) == [CaptionBlock("What is a WAL?", "Raj Patel")]


def test_ocr_inline_speaker_lines():
    assert lines_to_blocks(["Raj Patel: What is a", "write-ahead log?"]) == [
        CaptionBlock("What is a write-ahead log?", "Raj Patel")]


def test_zoom_replacing_subtitles_merge(clock):
    """Zoom replaces the subtitle line as speech continues; growth must merge."""
    buf = CaptionBuffer(clock=clock)
    for t in ["how do you", "how do you handle back", "how do you handle back pressure in Kafka consumers"]:
        buf.update([CaptionBlock(t)])
        clock.advance(0.3)
    assert [p.text for p in buf.paragraphs()] == ["how do you handle back pressure in Kafka consumers"]


# ------------------------------------------------------------ languages without spaces / region label
def test_cjk_growth_is_one_paragraph(clock):  # CJK captions still work
    buf = CaptionBuffer(clock=clock)
    for t in ["あなたの名", "あなたの名前やら人工面と", "あなたの名前やら人工面と読んでいますか？"]:
        buf.update([CaptionBlock(t, "田中")])
        clock.advance(0.3)
    paras = buf.paragraphs()
    assert len(paras) == 1 and paras[0].text == "あなたの名前やら人工面と読んでいますか？"


def test_cjk_repeated_snapshot_not_duplicated(clock):
    buf = CaptionBuffer(clock=clock)
    snap = [CaptionBlock("自己紹介してください。", "田中"), CaptionBlock("はい、山田です。", "You")]
    for _ in range(10):
        buf.update(snap)
        clock.advance(0.25)
    assert [p.text for p in buf.paragraphs()] == ["自己紹介してください。", "はい、山田です。"]


def test_region_label_text_is_ignored():
    """Real Meet: the caption region's own label 'Captions' showed up as a question."""
    from app.capture.accessibility_capture import AccessibilityCaptionSource
    src = AccessibilityCaptionSource(lambda: 0, ["Captions"], ["arrow_downward"])
    region = AxNode(CT_Group, "Captions", children=[
        AxNode(CT_Text, "Captions"),
        AxNode(CT_Group, children=[AxNode(CT_Text, "You")]),
        AxNode(CT_Group, children=[AxNode(CT_Text, "Okay, okay. I am introducing myself.")]),
    ])
    blocks = parse_caption_region(region, src._ignore)
    assert blocks == [CaptionBlock("Okay, okay. I am introducing myself.", "You")]
    buf = CaptionBuffer()
    buf.update(blocks)
    assert buf.build_question(2, ["You"]).text == "You: Okay, okay. I am introducing myself."
