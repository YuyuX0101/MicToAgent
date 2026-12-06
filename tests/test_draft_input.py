"""粘贴路径：不抢焦点、先图后字、按模式决定是否回车。"""

import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))

import draft_input as d  # noqa: E402
import clipboard_image as ci  # noqa: E402


@pytest.fixture(autouse=True)
def _use_windows_draft_backend(monkeypatch):
    monkeypatch.setattr(d, "_HAS_DARWIN", False)
    monkeypatch.setattr(ci.sys, "platform", "win32")


def test_no_force_foreground():
    assert not hasattr(d, "_force_foreground")


def test_omnibox_rejected():
    assert not d.is_composer_focus(
        control_type="EditControl",
        name="Address and search bar",
        top_inset=40,
        control_height=24,
        window_height=800,
    )


def test_toolbar_edit_rejected():
    assert not d.is_composer_focus(
        control_type="EditControl",
        name="Ask",
        top_inset=20,
        control_height=24,
        window_height=800,
    )


def test_page_edit_accepted():
    assert d.is_composer_focus(
        control_type="EditControl",
        name="Ask Kimi",
        top_inset=420,
        control_height=80,
        window_height=800,
    )


def test_full_page_document_rejected():
    assert not d.is_composer_focus(
        control_type="DocumentControl",
        name="",
        top_inset=100,
        control_height=700,
        window_height=800,
    )


def test_composer_document_accepted():
    assert d.is_composer_focus(
        control_type="DocumentControl",
        name="",
        top_inset=500,
        control_height=120,
        window_height=800,
    )


def test_paste_skips_when_not_foreground(monkeypatch):
    monkeypatch.setattr(d, "_HAS_WIN", True)
    monkeypatch.setattr(d, "foreground_kimi_state", lambda port: ("away", None))
    keys = []
    monkeypatch.setattr(d, "_send_keys", lambda *a: keys.append(a))
    assert d.paste_into_composer("你好", 58627, True) == d.NOT_FOREGROUND
    assert keys == []


def test_paste_skips_when_composer_unfocused(monkeypatch):
    monkeypatch.setattr(d, "_HAS_WIN", True)
    monkeypatch.setattr(d, "foreground_kimi_state", lambda port: ("session", "s1"))
    monkeypatch.setattr(d, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(d, "_composer_focused", lambda hwnd: False)
    keys = []
    monkeypatch.setattr(d, "_send_keys", lambda *a: keys.append(a))
    assert d.paste_into_composer("你好", 58627, True) == d.NOT_COMPOSER
    assert keys == []


def _stub_ready(monkeypatch):
    monkeypatch.setattr(d, "_HAS_WIN", True)
    monkeypatch.setattr(d, "foreground_kimi_state", lambda port: ("session", "s1"))
    monkeypatch.setattr(d, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(d, "_composer_focused", lambda hwnd: True)
    monkeypatch.setattr(d, "_IMAGE_SETTLE_SEC", 0)
    monkeypatch.setattr(d, "_KEY_GAP_SEC", 0)


def test_image_then_text_then_enter(monkeypatch):
    _stub_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [(d._CF_DIB, 1)])
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: True)
    monkeypatch.setattr(d, "_set_clipboard_text", lambda t: calls.append(("set", t)) or True)
    monkeypatch.setattr(d, "_send_keys", lambda *a: calls.append(("keys", a)))
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: calls.append("restore"))

    assert d.paste_into_composer("你好", 58627, True) == d.OK
    assert calls[0] == ("keys", (d._VK_CONTROL, d._VK_V))
    assert calls[1] == ("set", "你好")
    assert calls[2] == ("keys", (d._VK_CONTROL, d._VK_V))
    assert calls[3] == ("keys", (d._VK_RETURN,))
    assert calls[4] == "restore"


def test_compose_does_not_press_enter(monkeypatch):
    _stub_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [])
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: False)
    monkeypatch.setattr(d, "_set_clipboard_text", lambda t: True)
    monkeypatch.setattr(d, "_send_keys", lambda *a: calls.append(a))
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: None)

    assert d.paste_into_composer("草稿", 58627, False) == d.OK
    assert (d._VK_RETURN,) not in calls
    assert (d._VK_CONTROL, d._VK_V) in calls


def test_nonbrowser_skips_omnibox_and_toolbar_checks():
    # browser=False（Electron 无地址栏）：omnibox 关键词和顶部工具栏距离不查
    assert d.is_composer_focus(
        control_type="EditControl",
        name="Address and search bar",
        top_inset=10,
        control_height=80,
        window_height=800,
        browser=False,
    )


def test_submit_key_vks_mapping():
    assert d.submit_key_vks("enter") == (d._VK_RETURN,)
    assert d.submit_key_vks("ctrl+enter") == (d._VK_CONTROL, d._VK_RETURN)
    assert d.submit_key_vks("shift+enter") == (d._VK_SHIFT, d._VK_RETURN)
    assert d.submit_key_vks(None) == (d._VK_RETURN,)
    assert d.submit_key_vks("未知键") == (d._VK_RETURN,)


def _stub_dsh_ready(monkeypatch):
    monkeypatch.setattr(d, "_HAS_WIN", True)
    monkeypatch.setattr(d, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(d, "_composer_focused", lambda hwnd, browser=True: True)
    monkeypatch.setattr(d, "_IMAGE_SETTLE_SEC", 0)
    monkeypatch.setattr(d, "_KEY_GAP_SEC", 0)


def test_dsh_paste_image_then_text_then_enter(monkeypatch):
    """dsh 路径：剪贴板有图先贴图，再贴文字，最后按 enter。"""
    _stub_dsh_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [(d._CF_DIB, 1)])
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: True)
    monkeypatch.setattr(d, "_set_clipboard_text", lambda t: calls.append(("set", t)) or True)
    monkeypatch.setattr(d, "_send_keys", lambda *a: calls.append(("keys", a)))
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: calls.append("restore"))

    assert d.paste_into_dsh("你好", True, foreground_ok=lambda: True) == d.OK
    assert calls[0] == ("keys", (d._VK_CONTROL, d._VK_V))
    assert calls[1] == ("set", "你好")
    assert calls[2] == ("keys", (d._VK_CONTROL, d._VK_V))
    assert calls[3] == ("keys", (d._VK_RETURN,))
    assert calls[4] == "restore"


def test_dsh_paste_custom_submit_key(monkeypatch):
    _stub_dsh_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [])
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: False)
    monkeypatch.setattr(d, "_set_clipboard_text", lambda t: True)
    monkeypatch.setattr(d, "_send_keys", lambda *a: calls.append(a))
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: None)

    assert d.paste_into_dsh(
        "你好", True, foreground_ok=lambda: True, submit_key="ctrl+enter") == d.OK
    assert (d._VK_CONTROL, d._VK_RETURN) in calls


def test_dsh_paste_skips_when_not_foreground(monkeypatch):
    _stub_dsh_ready(monkeypatch)
    keys = []
    monkeypatch.setattr(d, "_send_keys", lambda *a: keys.append(a))
    assert d.paste_into_dsh("你好", True, foreground_ok=lambda: False) == d.NOT_FOREGROUND
    assert keys == []


def test_kimi_dialog_steer_shortcut(monkeypatch):
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: False)
    _stub_ready(monkeypatch)
    keys = []
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [])
    monkeypatch.setattr(d, "_set_clipboard_text", lambda text: True)
    monkeypatch.setattr(d, "_send_keys", lambda *vks: keys.append(vks))
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: None)
    assert d.paste_into_composer("追加", 58627, steer_session="s1") == d.OK
    assert keys == [(d._VK_CONTROL, d._VK_V), (d._VK_CONTROL, d._VK_S)]
    assert d.paste_into_composer("追加", 58627, steer_session="s2") == d.NOT_FOREGROUND
    assert len(keys) == 2


def test_desktop_paste_does_not_submit_after_focus_change(monkeypatch):
    _stub_dsh_ready(monkeypatch)
    keys, restored = [], []
    identities = iter([(42,), (42,), (43,)])
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [])
    monkeypatch.setattr(d, "_set_clipboard_text", lambda text: True)
    monkeypatch.setattr(d, "_send_keys", lambda *vks: keys.append(vks))
    monkeypatch.setattr(d, "_restore_clipboard", restored.append)
    result = d.paste_into_desktop_composer(
        "追加", True, foreground_ok=lambda: True,
        focus_identity=lambda hwnd: next(identities),
        submit_action=lambda *_: keys.append("submit"), include_image=False,
    )
    assert result == d.NOT_COMPOSER
    assert keys == [(d._VK_CONTROL, d._VK_V)]
    assert restored == [[]]


def _clipboard_formats(monkeypatch, *formats):
    user32 = SimpleNamespace(IsClipboardFormatAvailable=lambda value: value in formats)
    monkeypatch.setattr(ci.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(ci, "clipboard_sequence", lambda: 32)


@pytest.mark.parametrize("format_id", [ci._CF_UNICODETEXT, ci._CF_HDROP])
def test_clipboard_text_and_file_lists_are_excluded(monkeypatch, format_id):
    _clipboard_formats(monkeypatch, format_id)
    monkeypatch.setattr(ci.ImageGrab, "grabclipboard", lambda: pytest.fail("不应读取该剪贴板"))
    assert ci.read_clipboard_image() is None


def test_clipboard_single_image_is_read_as_png(monkeypatch):
    _clipboard_formats(monkeypatch)
    monkeypatch.setattr(ci.ImageGrab, "grabclipboard", lambda: ci.Image.new("RGB", (2, 3)))
    image = ci.read_clipboard_image()
    assert image.sequence == 32
    with ci.Image.open(BytesIO(image.png)) as decoded:
        assert (decoded.format, decoded.size) == ("PNG", (2, 3))


def test_clipboard_animated_image_is_excluded(monkeypatch):
    _clipboard_formats(monkeypatch)
    with (
        BytesIO() as buffer,
        ci.Image.new("RGB", (2, 3), "red") as red,
        ci.Image.new("RGB", (2, 3), "blue") as blue,
    ):
        red.save(buffer, format="GIF", save_all=True, append_images=[blue])
        gif = buffer.getvalue()
    monkeypatch.setattr(ci.ImageGrab, "grabclipboard", lambda: ci.Image.open(BytesIO(gif)))
    assert ci.read_clipboard_image() is None


def test_paste_does_not_attach_replaced_clipboard_image(monkeypatch):
    _stub_ready(monkeypatch)
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: [(d._CF_DIB, 1)])
    monkeypatch.setattr(d, "_snapshot_has_image", lambda snap: True)
    monkeypatch.setattr(d, "clipboard_sequence", lambda: 33)
    monkeypatch.setattr(d, "_set_clipboard_text", lambda text: True)
    monkeypatch.setattr(d, "_restore_clipboard", lambda snap: None)
    keys = []
    monkeypatch.setattr(d, "_send_keys", lambda *vks: keys.append(vks))
    assert d.paste_into_composer("这张图", 58627, image_sequence=32) == d.OK
    assert keys == [(d._VK_CONTROL, d._VK_V), (d._VK_RETURN,)]


def test_codex_composer_is_linked_to_outer_window(monkeypatch):
    from targets import codex

    class Node:
        def __init__(self, handle, parent=None):
            self.NativeWindowHandle = handle
            self.parent = parent

        def GetParentControl(self):
            return self.parent

    parent = Node(1)
    parent = Node(98, parent)  # 渲染器 HWND
    for _ in range(33):
        parent = Node(0, parent)
    focused = Node(0, parent)
    focused.ControlTypeName = "EditControl"
    focused.IsEnabled = True
    focused.Name = "和 Codex 一起工作"
    focused.ClassName = "ProseMirror ProseMirror-focused"
    monkeypatch.setattr(codex, "auto", SimpleNamespace(GetFocusedControl=lambda: focused))

    assert codex._composer(1) is focused
    assert codex._composer(2) is None
    focused.Name = "或自行撰写回复"
    assert codex._composer(1) is None


def test_codex_fast_focuses_empty_composer_and_protects_draft(monkeypatch):
    from targets import codex

    focused = []
    value = SimpleNamespace(Value="和 Codex 一起工作\n")
    child = SimpleNamespace(ClassName="placeholder before:composer-placeholder")
    composer = SimpleNamespace(
        ControlTypeName="EditControl", IsEnabled=True, IsOffscreen=False,
        Name="和 Codex 一起工作", ClassName="ProseMirror", HasKeyboardFocus=False,
        GetValuePattern=lambda: value, GetFirstChildControl=lambda: child,
        GetRuntimeId=lambda: (42,), SetFocus=lambda: focused.append(True) or True,
    )
    monkeypatch.setattr(codex, "_composer", lambda hwnd: None)
    monkeypatch.setattr(codex, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(codex, "_focus_identity", lambda hwnd: (42,))
    monkeypatch.setattr(codex, "auto", SimpleNamespace(
        ControlFromHandle=lambda hwnd: object(),
        WalkControl=lambda *_a, **_k: [(composer, 1)],
    ))

    assert codex._prepare_fast(1) is None
    assert focused == [True]
    value.Value = "已有草稿"
    assert codex._prepare_fast(1) == codex._DRAFT_PRESENT
    assert focused == [True]


@pytest.mark.parametrize(
    ("label", "expected"),
    [("发送", "invoke"), ("Steer", "invoke"), ("排队", "shortcut")],
)
def test_codex_uses_steer_in_place_of_queue(monkeypatch, label, expected):
    from targets import codex

    calls = []
    pattern = SimpleNamespace(Invoke=lambda: calls.append("invoke"))
    button = SimpleNamespace(
        ControlTypeName="ButtonControl", IsEnabled=True, Name=label,
        GetInvokePattern=lambda: pattern,
    )
    parent = object()
    composer = SimpleNamespace(GetParentControl=lambda: parent)
    monkeypatch.setattr(codex, "_composer", lambda hwnd: composer)
    monkeypatch.setattr(codex, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(codex, "_focus_identity", lambda hwnd: (42,))
    monkeypatch.setattr(codex, "auto", SimpleNamespace(WalkControl=lambda *_a, **_k: [(button, 1)]))

    def shortcut(*keys):
        assert keys == d.submit_key_vks("ctrl+shift+enter")
        calls.append("shortcut")

    monkeypatch.setattr(codex, "_send_keys", shortcut)
    assert codex._submit(1, (42,)) == d.OK
    assert calls == [expected]
