import pytest

from app.hotkeys.global_hotkeys import (MOD_CONTROL, MOD_SHIFT, WM_HOTKEY, GlobalHotkeyManager,
                                        HotkeyParseError, parse_hotkey)


def test_parse_ctrl_enter():
    hk = parse_hotkey("ctrl+enter")
    assert hk.modifiers == MOD_CONTROL and hk.vk == 0x0D
    assert hk.text == "Ctrl+Enter"


def test_parse_case_and_spaces():
    hk = parse_hotkey(" Ctrl + Shift + R ")
    assert hk.modifiers == MOD_CONTROL | MOD_SHIFT and hk.vk == ord("R")


def test_parse_function_key():
    assert parse_hotkey("alt+f9").vk == 0x78


@pytest.mark.parametrize("bad", ["", "enter", "ctrl+", "ctrl+a+b", "ctrl+nosuchkey", "ctrl+shift"])
def test_parse_errors(bad):
    with pytest.raises(HotkeyParseError):
        parse_hotkey(bad)


class FakeApi:
    def __init__(self, taken=()):
        self.taken = set(taken)
        self.registered = {}

    def register(self, hid, mods, vk):
        if (mods, vk) in self.taken:
            return False, 1409
        self.registered[hid] = (mods, vk)
        return True, 0

    def unregister(self, hid):
        self.registered.pop(hid, None)


def _manager(api):
    calls = []
    m = GlobalHotkeyManager(api=api)
    m.set_bindings({
        "ask": ("ctrl+enter", lambda: calls.append("ask")),
        "regenerate": ("ctrl+shift+r", lambda: calls.append("regenerate")),
        "copy": ("ctrl+shift+c", lambda: calls.append("copy")),
    })
    return m, calls


def test_register_and_dispatch():
    api = FakeApi()
    m, calls = _manager(api)
    results = m.register_all()
    assert all(r.ok for r in results)
    ask_id = next(hid for hid, a in m._id_to_action.items() if a == "ask")
    m.dispatch(ask_id)
    m.dispatch(999)  # unknown id ignored
    assert calls == ["ask"]


def test_conflict_reported_not_raised():
    api = FakeApi(taken={(MOD_CONTROL | MOD_SHIFT, ord("C"))})
    m, calls = _manager(api)
    results = {r.action: r for r in m.register_all()}
    assert results["ask"].ok
    assert not results["copy"].ok
    assert "another application" in results["copy"].error


def test_duplicate_binding_rejected():
    api = FakeApi()
    m = GlobalHotkeyManager(api=api)
    m.set_bindings({"a": ("ctrl+k", lambda: None), "b": ("Ctrl+K", lambda: None)})
    results = {r.action: r for r in m.register_all()}
    assert results["a"].ok and not results["b"].ok


def test_reregister_unregisters_old():
    api = FakeApi()
    m, _ = _manager(api)
    m.register_all()
    m.set_bindings({"ask": ("alt+q", lambda: None)})
    m.register_all()
    assert list(api.registered.values()) == [(0x0001, ord("Q"))]


def test_callback_exception_does_not_kill_dispatch():
    api = FakeApi()
    m = GlobalHotkeyManager(api=api)

    def boom():
        raise RuntimeError("x")
    m.set_bindings({"ask": ("ctrl+enter", boom)})
    m.register_all()
    m.dispatch(1)  # must not raise


def test_real_message_loop_starts_and_stops():
    """Integration: real RegisterHotKey on Windows with an unlikely combination."""
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows only")
    results = []
    m = GlobalHotkeyManager(on_result=results.extend)
    m.set_bindings({"probe": ("ctrl+alt+shift+f23", lambda: None)})
    m.start()
    m.stop()
    assert results and results[0].action == "probe"
    assert WM_HOTKEY == 0x0312
