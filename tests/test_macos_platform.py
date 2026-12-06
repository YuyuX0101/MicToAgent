"""macOS 平台分支（以 AppKit / AppleScript / POSIX 模拟替身验证）。"""

import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))

import clipboard_image as ci  # noqa: E402
import notifications  # noqa: E402
import platform_compat as pc  # noqa: E402
import runtime_state as rs  # noqa: E402
import target_resolver as tr  # noqa: E402
from targets import dsh  # noqa: E402


def _png_bytes() -> bytes:
    with io.BytesIO() as buffer:
        Image.new("RGB", (2, 3), "red").save(buffer, format="PNG")
        return buffer.getvalue()


def _appkit(board):
    return SimpleNamespace(
        NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board),
        NSPasteboardTypePNG="public.png",
        NSPasteboardTypeTIFF="public.tiff",
        NSPasteboardTypeJPEG="public.jpeg",
        NSStringPboardType="public.utf8-plain-text",
        NSFilenamesPboardType="filenames",
        NSFilesPromisePboardType="promise",
    )


def test_mac_python_path_and_process_kwargs(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(pc, "project_root", lambda: tmp_path)
    assert pc.venv_python() == tmp_path / ".venv" / "bin" / "python"
    assert pc.venv_python(gui=True) == tmp_path / ".venv" / "bin" / "python"
    assert pc.popen_kwargs() == {}


def test_posix_mutex_contention(monkeypatch, tmp_path):
    class Handle:
        def fileno(self):
            return 7

        def close(self):
            pass

    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(pc.Path, "open", lambda *_args, **_kwargs: Handle())
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(
        LOCK_EX=1, LOCK_NB=2, LOCK_UN=4,
        flock=lambda *_args: (_ for _ in ()).throw(OSError("busy")),
    ))
    created, _ = pc.create_mutex("mac-test")
    assert not created
    assert pc.mutex_exists("mac-test") is True


def test_darwin_assistant_pid_filter(monkeypatch):
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    result = SimpleNamespace(stdout=(
        f"{os.getpid()} python /tmp/voice-core.py\n"
        "321 python /tmp/adapter.py\n"
        "322 python /tmp/panel.pyw\n"
        "999 python /tmp/other.py\n"
    ))
    monkeypatch.setattr(pc.subprocess, "run", lambda *_args, **_kwargs: result)
    assert pc.assistant_pids() == [321, 322]


def test_macos_notification_escapes_text(monkeypatch):
    calls = []
    monkeypatch.setattr(notifications.os, "name", "posix")
    monkeypatch.setattr(notifications.sys, "platform", "darwin")
    monkeypatch.setattr(notifications.subprocess, "Popen", lambda *args, **kwargs: calls.append(args[0]))
    notifications.system_notify('图片 "已发送"\n第二行')
    assert len(calls) == 1
    assert calls[0][0] == "osascript"
    assert '图片 \\"已发送\\" 第二行' in calls[0][-1]


def test_launch_agent_roundtrip(tmp_path, monkeypatch):
    root = tmp_path / "root"
    python = root / ".venv" / "bin" / "python"
    launcher = root / "voice-bridge" / "voice-launcher.pyw"
    python.parent.mkdir(parents=True)
    launcher.parent.mkdir(parents=True)
    python.touch()
    launcher.touch()
    agent = tmp_path / "com.mictoagent.launcher.plist"
    monkeypatch.setattr(rs, "IS_MACOS", True)
    monkeypatch.setattr(rs, "startup_shortcut_path", lambda: agent)
    monkeypatch.setattr(rs, "venv_python", lambda: python)
    monkeypatch.setattr(rs, "project_root", lambda: root)
    monkeypatch.setattr(rs, "bridge_dir", lambda: launcher.parent)

    rs.set_autostart(True)
    content = agent.read_text(encoding="utf-8")
    assert "<string>com.mictoagent.launcher</string>" in content
    assert f"<string>{python}</string>" in content
    assert f"<string>{launcher}</string>" in content
    assert "<key>RunAtLoad</key>" in content
    assert "<key>KeepAlive</key>" in content
    rs.set_autostart(False)
    assert not agent.exists()


def test_macos_clipboard_reads_single_png(monkeypatch):
    png = _png_bytes()
    board = SimpleNamespace(
        types=lambda: ["public.png"],
        dataForType_=lambda kind: png,
        changeCount=lambda: 32,
    )
    monkeypatch.setitem(sys.modules, "AppKit", _appkit(board))
    monkeypatch.setattr(ci, "clipboard_sequence", lambda: 32)
    image = ci._read_darwin_clipboard_image(32)
    assert image.sequence == 32
    assert image.png == png


def test_macos_clipboard_rejects_text(monkeypatch):
    board = SimpleNamespace(
        types=lambda: ["public.png", "public.utf8-plain-text"],
        dataForType_=lambda kind: pytest.fail("不应读取混合内容"),
    )
    monkeypatch.setitem(sys.modules, "AppKit", _appkit(board))
    assert ci._read_darwin_clipboard_image(32) is None


def test_macos_clipboard_change_count(monkeypatch):
    board = SimpleNamespace(changeCount=lambda: 41)
    monkeypatch.setitem(sys.modules, "AppKit", _appkit(board))
    monkeypatch.setattr(ci.sys, "platform", "darwin")
    assert ci.clipboard_sequence() == 41


def test_macos_browser_url_and_session_resolution(monkeypatch):
    url = "localhost:58627/sessions/session_mac"
    monkeypatch.setattr(tr.sys, "platform", "darwin")
    monkeypatch.setattr(tr, "_darwin_front_app", lambda: (
        "Google Chrome", "/Applications/Google Chrome.app", "Kimi",
    ))
    monkeypatch.setattr(tr, "_darwin_browser_url", lambda _name: url)
    assert tr.foreground_kimi_state(58627) == ("session", "session_mac")
    assert tr.window_process_path(1) == "/Applications/Google Chrome.app"

    resolver = tr.FollowUiResolver("http://127.0.0.1:58627")
    monkeypatch.setattr(tr, "_darwin_browser_urls", lambda: [url])
    resolver._poll_once()
    assert resolver.available is True
    assert resolver.current_target() == ("http://127.0.0.1:58627", "session_mac")


def test_macos_dsh_listener_and_process_path(monkeypatch):
    result = SimpleNamespace(
        returncode=0,
        stdout="python 321 travis 3u IPv4 0xabc TCP 127.0.0.1:58628 (LISTEN)\n",
    )
    monkeypatch.setattr(dsh.sys, "platform", "darwin")
    monkeypatch.setattr(dsh.subprocess, "run", lambda *_args, **_kwargs: result)
    assert dsh._list_loopback_listeners() == [(58628, 321)]
    assert dsh._process_image_path(321) == result.stdout.strip()


def test_darwin_input_clipboard_and_key_mapping(monkeypatch):
    png = _png_bytes()
    writes = []

    class Board:
        def types(self):
            return ["public.png"]

        def dataForType_(self, _kind):
            return png

        def clearContents(self):
            writes.append(("clear",))

        def setData_forType_(self, data, kind):
            writes.append(("data", data, kind))
            return True

        def setString_forType_(self, text, kind):
            writes.append(("text", text, kind))
            return True

        def stringForType_(self, _kind):
            return "codex://threads/example"

    board = Board()
    monkeypatch.setitem(sys.modules, "AppKit", _appkit(board))
    monkeypatch.delitem(sys.modules, "darwin_input", raising=False)
    import darwin_input as di

    snapshot = di.snapshot_clipboard()
    assert di.snapshot_has_image(snapshot) is True
    assert di.set_clipboard_text("hello") is True
    assert di.read_clipboard_text() == "codex://threads/example"
    di.restore_clipboard(snapshot)
    assert ("data", png, "public.png") in writes
    assert ("text", "hello", "public.utf8-plain-text") in writes

    key_calls = []

    class Controller:
        def press(self, key):
            key_calls.append(("press", key))

        def release(self, key):
            key_calls.append(("release", key))

    key = SimpleNamespace(cmd="cmd", shift="shift", alt="alt", enter="enter")
    keyboard = SimpleNamespace(
        Controller=Controller,
        Key=key,
        KeyCode=lambda char: f"key:{char}",
    )
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard)
    di.send_keys(0x11, 0x12, 0x4C)
    assert key_calls == [
        ("press", "cmd"), ("press", "alt"), ("press", "key:l"),
        ("release", "key:l"), ("release", "alt"), ("release", "cmd"),
    ]
