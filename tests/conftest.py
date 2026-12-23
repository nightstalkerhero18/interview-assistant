import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Never touch the real %APPDATA% settings during tests."""
    monkeypatch.setenv("MEET_ASSISTANT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    yield


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@pytest.fixture
def clock():
    return FakeClock()


def pytest_unconfigure(config):
    """Qt's offscreen clipboard crashes Python at exit if it still holds a QMimeData set from Python
    (the app puts the user's clipboard back after a send), which made passing runs report failure."""
    gui = sys.modules.get("PySide6.QtGui")
    app = gui.QGuiApplication.instance() if gui else None
    if app is not None and app.platformName() == "offscreen":  # never the user's real clipboard
        app.clipboard().clear()
