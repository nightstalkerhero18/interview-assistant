"""Developer check: paste/send into a local ChatGPT stand-in page.

Launches a temporary Chrome profile showing tests/fixtures/chatgpt_mock.html
(title "ChatGPT"), runs the real ChatGPTBridge with auto-send, then reads the
mock page's "Sent messages" log through UI Automation to confirm the text
arrived. Your clipboard is restored afterwards. Briefly takes keyboard focus.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QMimeData  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.chatgpt.bridge import ChatGPTBridge, find_chatgpt_windows  # noqa: E402

CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
TEXT = "Interviewer's question (test): How do you monitor consumer lag?"


def read_sent_log(hwnd: int) -> str:
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        ctrl = auto.ControlFromHandle(hwnd)
        texts = [c.Name for c, _ in auto.WalkControl(ctrl, maxDepth=40) if c.Name.startswith("SENT:")]
    return "\n".join(texts)


def main() -> int:
    app = QApplication(sys.argv[:1])
    cb = app.clipboard()
    from app.controller import snapshot_clipboard
    saved = snapshot_clipboard(cb)
    profile = Path(tempfile.mkdtemp(prefix="chatgpt_mock_"))
    page_file = ROOT / "tests" / "fixtures" / "chatgpt_mock.html"
    if "--long" in sys.argv:  # a long chat, as in a real interview: many nested messages before the box
        html = page_file.read_text(encoding="utf-8")
        turns = "".join(f'<article><div><div><p>Question {i}: How did you design it?</p><ul><li>point a</li>'
                        f'<li>point b</li></ul><p>{"This is the body of the answer. " * 20}</p></div></div></article>'
                        for i in range(150))
        html = html.replace('<div role="log"', f'<main>{turns}</main><div role="log"', 1)
        page_file = profile / "chatgpt_long.html"
        page_file.write_text(html, encoding="utf-8")
    page = page_file.as_uri()
    already_open = {w.hwnd for w in find_chatgpt_windows()}  # never test in the real ChatGPT
    proc = subprocess.Popen([str(CHROME), "--force-renderer-accessibility", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--new-window", page])
    try:
        target = None
        for _ in range(40):
            time.sleep(0.25)
            target = next((w for w in find_chatgpt_windows() if w.kind == "chrome" and w.title.startswith("ChatGPT")
                           and w.hwnd not in already_open), None)
            if target:
                break
        if not target:
            print("FAIL: mock ChatGPT window not found")
            return 1
        print("Target:", target.label)
        time.sleep(1.0)
        cb.setText(TEXT)
        app.processEvents()
        # restore focus to the user's window between steps is handled by the bridge
        bridge = ChatGPTBridge(finder=lambda: [target])
        before = bridge.win.foreground()

        def send(**kwargs):
            """Like the app: on a thread, while this one stays free to hand out the clipboard text."""
            out = []
            t = threading.Thread(target=lambda: out.append(bridge.send(0, meeting_hwnd=0, message=TEXT, **kwargs)))
            t.start()
            while t.is_alive():
                app.processEvents()
                time.sleep(0.002)
            return out[0]

        # 1) auto-submit: must arrive in the page's "sent" log
        res1 = send(auto_send=True, restore_focus=True)
        print(f"1 auto-submit: ok={res1.ok} '{res1.message}' focus={res1.focus_ms} ms "
              f"paste={res1.paste_ms} ms total={res1.total_ms} ms")
        time.sleep(0.6)
        print("  focus returned to previous window:", bridge.win.foreground() == before)
        # 2) paste only: text stays in the message box
        res2 = send(auto_send=False, restore_focus=False)
        print(f"2 paste only : ok={res2.ok} '{res2.message}'")
        # 3) box holds a draft: must be sent together with the message
        bridge.win.activate(target.hwnd)
        time.sleep(0.2)
        bridge.win.press(0x23)  # End
        bridge.win.press(0x58)  # types "x", so the text is no longer exactly our own paste
        time.sleep(0.2)
        res3 = send(auto_send=True, restore_focus=True)
        print(f"3 box has text: ok={res3.ok} '{res3.message}'")
        sent = read_sent_log(target.hwnd)
        print("Mock page received:", sent or "(nothing)")
        good = res1.ok and res2.ok and res3.ok and sent.count("SENT:") == 2 and sent.count(TEXT) == 3
        print("RESULT:", "PASS" if good else "FAIL")
        return 0 if good else 1
    finally:
        cb.setMimeData(saved)
        app.processEvents()
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        time.sleep(1.0)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
