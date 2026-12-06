"""Codex 原生队列的提交协议与前台插话保护。"""

import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))

import codex_queue as cq  # noqa: E402
import draft_input as d  # noqa: E402
from codex_queue import CodexQueue, bundled_cli_path  # noqa: E402
from targets import codex  # noqa: E402


@pytest.fixture(autouse=True)
def _use_windows_codex_backend(monkeypatch):
    monkeypatch.setattr(codex.sys, "platform", "win32")
    monkeypatch.setattr(cq.sys, "platform", "win32")


def test_queue_enqueues_text_and_image_and_reads_position():
    rpc = CodexQueue.__new__(CodexQueue)
    calls = []
    responses = iter([
        {"queuedSubmission": {"id": "new-item"}},
        {"data": [{"id": "existing"}, {"id": "new-item"}], "nextCursor": None},
    ])

    def request(method, params):
        calls.append((method, params))
        return next(responses)

    rpc._request = request
    item = rpc.enqueue("thread-1", "看看这张图", b"png-bytes")
    assert item.id == "new-item"
    assert item.position == 2
    assert [method for method, _ in calls] == ["thread/queue/add", "thread/queue/list"]
    content = calls[0][1]["input"]
    assert content[0] == {"type": "text", "text": "看看这张图", "text_elements": []}
    assert content[1]["type"] == "image"
    assert base64.b64decode(content[1]["url"].split(",", 1)[1]) == b"png-bytes"


def test_queue_item_consumed_before_list_needs_no_ui_action():
    rpc = CodexQueue.__new__(CodexQueue)
    responses = iter([
        {"queuedSubmission": {"id": "new-item"}},
        {"data": [], "nextCursor": None},
    ])
    rpc._request = lambda *_args: next(responses)
    assert rpc.enqueue("thread-1", "直接发送", None).position is None


def test_bundled_cli_comes_from_running_codex(tmp_path):
    app = tmp_path / "app"
    resources = app / "resources"
    resources.mkdir(parents=True)
    cli = resources / "codex.exe"
    cli.touch()
    assert bundled_cli_path(str(app / "ChatGPT.exe")) == cli
    assert bundled_cli_path(str(app / "missing" / "ChatGPT.exe")) is None


def test_codex_link_accepts_only_plain_local_thread():
    thread_id = "414fc16a-1f6c-42ea-af8e-31e440f58b1d"
    assert codex.thread_id_from_link(f"codex://threads/{thread_id}") == thread_id
    assert codex.thread_id_from_link(f"codex://threads/{thread_id}?hostId=other") is None
    assert codex.thread_id_from_link(f"https://chatgpt.com/c/{thread_id}") is None
    assert codex.thread_id_from_link("codex://threads/new") is None


def test_queued_group_requires_position_and_preview(monkeypatch):
    expected = SimpleNamespace(
        ControlTypeName="GroupControl", IsOffscreen=False,
        Name="Preview queued message 2: 需要插话",
    )
    other = SimpleNamespace(
        ControlTypeName="GroupControl", IsOffscreen=False,
        Name="Preview queued message 1: 其他消息",
    )
    monkeypatch.setattr(codex, "auto", SimpleNamespace(
        ControlFromHandle=lambda hwnd: object(),
        WalkControl=lambda *_args, **_kwargs: [(other, 1), (expected, 2)],
    ))
    assert codex._queued_group(1, 2, "需要插话") is expected
    assert codex._queued_group(1, 1, "需要插话") is None
    assert codex._queued_group(1, 2, "不同消息") is None


def test_queued_group_matches_long_preview_without_guessing_duplicates(monkeypatch):
    text = "很长的语音" * 30
    preview = "很长的语音" * 15 + "很长的语"
    group = SimpleNamespace(
        ControlTypeName="GroupControl", IsOffscreen=False,
        Name=f"Preview queued message 3: {preview}…",
    )
    controls = [(group, 1)]
    monkeypatch.setattr(codex, "auto", SimpleNamespace(
        ControlFromHandle=lambda hwnd: object(),
        WalkControl=lambda *_args, **_kwargs: controls,
    ))
    assert codex._queued_group(1, 3, text) is group
    controls.append((group, 1))
    assert codex._queued_group(1, 3, text) is None


def test_invoke_queued_rechecks_thread_and_invokes_once(monkeypatch):
    calls = []
    action = SimpleNamespace(GetInvokePattern=lambda: SimpleNamespace(
        Invoke=lambda: calls.append("invoke"),
    ))
    monkeypatch.setattr(codex, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(codex, "_queued_group", lambda *_args: object())
    monkeypatch.setattr(codex, "_queued_action", lambda _group: action)
    monkeypatch.setattr(codex, "copy_codex_chat_link", lambda *_args: "thread-1")
    assert codex._invoke_queued(1, "thread-1", 2, "补充一点") == codex.OK
    assert calls == ["invoke"]


def test_invoke_queued_does_not_invoke_after_thread_switch(monkeypatch):
    calls = []
    action = SimpleNamespace(GetInvokePattern=lambda: SimpleNamespace(
        Invoke=lambda: calls.append("invoke"),
    ))
    monkeypatch.setattr(codex, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(codex, "_queued_group", lambda *_args: object())
    monkeypatch.setattr(codex, "_queued_action", lambda _group: action)
    monkeypatch.setattr(codex, "copy_codex_chat_link", lambda *_args: "thread-2")
    assert codex._invoke_queued(1, "thread-1", 2, "补充一点") == codex._QUEUE_PENDING
    assert calls == []


def test_target_fast_uses_native_queue_without_composer(monkeypatch):
    calls = []
    image_path = r"C:\Program Files\WindowsApps\OpenAI.Codex_1_x64__x\app\ChatGPT.exe"

    class FakeQueue:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def enqueue(self, thread_id, text, clipboard_png):
            calls.append(("enqueue", thread_id, text, clipboard_png))
            return SimpleNamespace(id="item-1", position=2)

        def contains(self, thread_id, queued_id):
            calls.append(("contains", thread_id, queued_id))
            return False

    monkeypatch.setattr(codex, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(codex, "window_process_path", lambda _hwnd: image_path)
    monkeypatch.setattr(codex, "copy_codex_chat_link", lambda *_args: "thread-1")
    monkeypatch.setattr(codex, "bundled_cli_path", lambda _path: Path("codex.exe"))
    monkeypatch.setattr(codex, "CodexQueue", lambda _path: FakeQueue())
    monkeypatch.setattr(codex, "_invoke_queued", lambda *args: calls.append(("invoke", args)) or codex.OK)

    target = codex.CodexTarget()
    assert target.submit_fast("补充一点", clipboard_png=b"png") == codex.OK
    assert calls == [
        ("enqueue", "thread-1", "补充一点", b"png"),
        ("invoke", (1, "thread-1", 2, "补充一点")),
        ("contains", "thread-1", "item-1"),
    ]


def test_copy_link_restores_original_clipboard_image(monkeypatch):
    thread_id = "414fc16a-1f6c-42ea-af8e-31e440f58b1d"
    original = [(d._CF_DIB, 1)]
    sequence = 21
    restored = []
    monkeypatch.setattr(d, "_HAS_WIN", True)
    monkeypatch.setattr(d, "_foreground_hwnd", lambda: 1)
    monkeypatch.setattr(d, "_snapshot_clipboard", lambda: original)
    monkeypatch.setattr(d, "clipboard_sequence", lambda: sequence)
    monkeypatch.setattr(d, "_read_clipboard_text", lambda: f"codex://threads/{thread_id}")
    monkeypatch.setattr(
        d, "_restore_clipboard",
        lambda snap, *, expected_sequence: restored.append((snap, expected_sequence)),
    )

    def shortcut(*keys):
        nonlocal sequence
        assert keys == (d._VK_CONTROL, d._VK_ALT, d._VK_L)
        sequence = 22

    monkeypatch.setattr(d, "_send_keys", shortcut)
    assert d.copy_codex_chat_link(1, codex.thread_id_from_link) == thread_id
    assert restored == [(original, 22)]


def test_queued_action_requires_unique_button_in_same_row(monkeypatch):
    group = SimpleNamespace()
    row = SimpleNamespace()
    group.GetParentControl = lambda: row
    button = SimpleNamespace(
        ControlTypeName="ButtonControl", IsEnabled=True, IsOffscreen=False, Name="Steer",
    )

    def walk(control, **_kwargs):
        if control is group:
            return []
        if control is row:
            return [(button, 1)]
        return []

    monkeypatch.setattr(codex, "auto", SimpleNamespace(WalkControl=walk))
    assert codex._queued_action(group) is button

    second = SimpleNamespace(
        ControlTypeName="ButtonControl", IsEnabled=True, IsOffscreen=False, Name="插话",
    )
    button.GetParentControl = lambda: row
    second.GetParentControl = lambda: row
    row.GetParentControl = lambda: None
    assert codex._queued_action(group) is button
    button.Name = "Steer"
    walk_row = walk
    monkeypatch.setattr(codex, "auto", SimpleNamespace(
        WalkControl=lambda control, **kwargs: (
            [(button, 1), (second, 1)] if control is row else walk_row(control, **kwargs)
        ),
    ))
    assert codex._queued_action(group) is None
