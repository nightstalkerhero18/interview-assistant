from app.processing.duplicate_detector import DuplicateDetector, question_key, similarity


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_key_ignores_spacing_and_punctuation():
    assert question_key("Since when  have you used Python?") == question_key("since when have you used Python")
    assert question_key("いつから 日本語を習いましたか？") == question_key("いつから日本語を習いましたか")  # CJK too
    assert similarity("How do you scale it?", "how do you scale it") == 1.0


def test_min_interval():
    c = Clock()
    d = DuplicateDetector(min_interval_s=2.0, clock=c)
    assert d.check("A?").send
    d.record_sent("A?")
    c.t += 1.0
    assert not d.check("B?").send
    c.t += 1.5
    assert d.check("B?").send


def test_duplicate_skipped_then_sent_on_second_press():
    c = Clock()
    d = DuplicateDetector(min_interval_s=0, clock=c)
    d.record_sent("How many years have you worked there?")
    c.t += 5
    first = d.check("How many years have you worked there")
    assert not first.send and "again" in first.reason
    c.t += 2
    assert d.check("How many years have you worked there?").send  # explicit repeat press within the window


def test_different_question_is_sent():
    c = Clock()
    d = DuplicateDetector(min_interval_s=0, clock=c)
    d.record_sent("How many years have you worked there?")
    c.t += 5
    assert d.check("Since when have you used Python?").send
