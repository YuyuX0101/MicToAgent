"""macOS AXUIElement 替身：输入框、发送按钮与 Codex 队列操作。"""

import sys
from pathlib import Path
from types import SimpleNamespace

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))


class Element:
    def __init__(self, role, name="", *, value="", children=None, enabled=True, offscreen=False):
        self.attrs = {
            "AXRole": role,
            "AXTitle": name,
            "AXValue": value,
            "AXChildren": children or [],
            "AXEnabled": enabled,
            "AXOffscreen": offscreen,
        }


def _load_ax(monkeypatch, root):
    actions = []

    def attribute(element, name, default):
        return element.attrs.get(name, default)

    def perform(element, action):
        actions.append((element, action))
        return 0

    def set_attribute(element, name, value):
        element.attrs[name] = value
        return 0

    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSWorkspace=SimpleNamespace(),
    ))
    monkeypatch.setitem(sys.modules, "ApplicationServices", SimpleNamespace(
        AXUIElementCopyAttributeValue=lambda element, name, _default: (0, attribute(element, name, None)),
        AXUIElementCreateApplication=lambda _pid: root,
        AXUIElementPerformAction=perform,
        AXUIElementSetAttributeValue=set_attribute,
        AXValueGetType=lambda _value: 0,
        AXValueGetValue=lambda *_args: (False, None),
        kAXValueCGPointType=1,
        kAXValueCGSizeType=2,
    ))
    monkeypatch.delitem(sys.modules, "mac_accessibility", raising=False)
    import mac_accessibility as ma

    monkeypatch.setattr(ma, "front_application", lambda: root)
    return ma, actions


def test_find_and_focus_composer(monkeypatch):
    editor = Element("AXTextArea", "Work with Codex")
    root = Element("AXApplication", children=[editor])
    root.attrs["AXFocusedUIElement"] = editor
    ma, _ = _load_ax(monkeypatch, root)
    labels = {"work with codex"}
    assert ma.find_composer(labels).name == "Work with Codex"
    assert ma.focused_composer_element(labels).name == "Work with Codex"
    assert ma.focus_element(ma.find_composer(labels)) is True
    assert editor.attrs["AXFocused"] is True
    assert ma.focused_composer(browser=False) is True


def test_composer_submit_uses_unique_native_button(monkeypatch):
    editor = Element("AXTextArea", "Work with Codex")
    button = Element("AXButton", "Steer")
    row = Element("AXGroup", children=[editor, button])
    root = Element("AXApplication", children=[row])
    ma, actions = _load_ax(monkeypatch, root)
    composer = next(node for node in ma.walk(root) if node.name == "Work with Codex")
    action = ma.composer_submit(composer, {"steer"}, set())
    assert action.name == "Steer"
    assert ma.press(action) is True
    assert actions == [(button, "AXPress")]


def test_queued_action_matches_exact_position_and_preview(monkeypatch):
    first = Element("AXGroup", "Preview queued message 1: 旧消息", children=[
        Element("AXButton", "Steer"),
    ])
    second = Element("AXGroup", "Preview queued message 2: 新插话", children=[
        Element("AXButton", "Steer"),
    ])
    root = Element("AXApplication", children=[first, second])
    ma, actions = _load_ax(monkeypatch, root)
    action = ma.queued_action(2, "新插话")
    assert action.name == "Steer"
    assert ma.press(action) is True
    assert len(actions) == 1
    assert ma.queued_action(1, "新插话") is None


def test_queued_action_rejects_ambiguous_matches(monkeypatch):
    first = Element("AXGroup", "Preview queued message 1: 相同", children=[
        Element("AXButton", "Steer"),
    ])
    second = Element("AXGroup", "Preview queued message 1: 相同", children=[
        Element("AXButton", "Steer"),
    ])
    root = Element("AXApplication", children=[first, second])
    ma, actions = _load_ax(monkeypatch, root)
    assert ma.queued_action(1, "相同") is None
    assert actions == []
