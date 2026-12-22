"""Keeps one copy of the app running.

A second copy could not register Ctrl+Enter (Windows gives a hotkey to one
program only), so presses kept going to an older copy. Seen in real use. A new
copy therefore asks the running one to quit and takes over.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

SERVER_NAME = "MeetAIAssistant-single-instance"
QUIT_MESSAGE = b"quit\n"


def _old_copy_running(name: str) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(name)
    ok = sock.waitForConnected(200)
    sock.abort()
    return ok


def take_over(parent: QObject, on_quit_request, name: str = SERVER_NAME, wait_s: float = 5.0) -> QLocalServer:
    """Ask a running copy to quit, wait for it, then listen for future newcomers."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(300):
        log.info("Another copy is running; asking it to quit")
        sock.write(QUIT_MESSAGE)
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and _old_copy_running(name):
            time.sleep(0.1)
        time.sleep(0.3)  # let it release its global hotkeys
    QLocalServer.removeServer(name)  # clears a stale name left by a crashed copy
    server = QLocalServer(parent)

    def handle():
        conn = server.nextPendingConnection()
        if conn is None:
            return

        def read():
            if bytes(conn.readAll()).startswith(QUIT_MESSAGE.strip()):
                log.info("A newer copy started; quitting")
                on_quit_request()
        conn.readyRead.connect(read)

    server.newConnection.connect(handle)
    if not server.listen(name):
        log.warning("Single-instance server not started: %s", server.errorString())
    return server
