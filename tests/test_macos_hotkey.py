"""macOS pynput 全局右 Ctrl 的双模热键行为。"""

import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))


class KeyCode:
    def __init__(self, vk):
        self.vk = vk

    def __hash__(self):
        return hash(self.vk)

    def __eq__(self, other):
        return isinstance(other, KeyCode) and self.vk == other.vk


class Listener:
    def __init__(self, **callbacks):
        self.callbacks = callbacks
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def test_pynput_right_ctrl_tap_and_hold(monkeypatch):
    keyboard = SimpleNamespace(KeyCode=KeyCode, Listener=Listener)
    mouse = SimpleNamespace(
        Button=SimpleNamespace(x1=object(), x2=object()),
        Listener=Listener,
    )
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace(
        keyboard=keyboard,
        mouse=mouse,
    ))
    spec = importlib.util.spec_from_file_location(
        "mic_gate_macos_test", VOICE_BRIDGE / "mic-gate.pyw",
        loader=SourceFileLoader("mic_gate_macos_test", str(VOICE_BRIDGE / "mic-gate.pyw")),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._input_listeners = []
    syncs = []
    monkeypatch.setattr(mod, "_sync", lambda: syncs.append(mod._gate_value()))
    mod._start_darwin_inputs()
    listener = mod._input_listeners[0]
    assert listener.started is True

    monkeypatch.setattr(mod.time, "monotonic", lambda: 100.0)
    listener.callbacks["on_press"](KeyCode(62))
    monkeypatch.setattr(mod.time, "monotonic", lambda: 100.2)
    listener.callbacks["on_release"](KeyCode(62))
    assert syncs == ["2", "1"]

    syncs.clear()
    monkeypatch.setattr(mod, "_toggle_on", False)
    monkeypatch.setattr(mod, "_ptt_held", False)
    monkeypatch.setattr(mod.time, "monotonic", lambda: 200.0)
    listener.callbacks["on_press"](KeyCode(62))
    monkeypatch.setattr(mod.time, "monotonic", lambda: 201.0)
    listener.callbacks["on_release"](KeyCode(62))
    assert syncs == ["2", "0"]

    mod._quit_tray()
    assert listener.stopped is True
