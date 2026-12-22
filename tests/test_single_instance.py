import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402

from app.utils.single_instance import take_over  # noqa: E402


def _spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def test_new_copy_asks_running_copy_to_quit():
    app = QCoreApplication.instance() or QCoreApplication([])
    name = f"MeetAIAssistant-test-{os.getpid()}"
    quits = []
    first = take_over(app, lambda: (quits.append("first"), first.close()), name=name, wait_s=0)
    assert first.isListening()
    # a second copy starts; its blocking wait happens while the first copy's events are pumped below
    QTimer.singleShot(0, lambda: None)
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(name)
    assert sock.waitForConnected(500)
    sock.write(b"quit\n")
    sock.waitForBytesWritten(500)
    _spin(300)
    assert quits == ["first"]
    second = take_over(app, lambda: None, name=name, wait_s=0.5)
    assert second.isListening()
    second.close()
