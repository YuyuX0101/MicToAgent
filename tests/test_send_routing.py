"""三种发送模式的适配器路由。"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))


@pytest.fixture()
def adapter(monkeypatch):
    import adapter as ad

    monkeypatch.setattr(ad._router, "choose", lambda: ad._target)
    monkeypatch.setattr(ad, "read_clipboard_image", lambda: None)
    return ad


LOCAL_BASE = "http://127.0.0.1:58627"


def _fake_resolver(sid=None, on_web=True):
    class FakeResolver:
        port = 58627

        def refresh(self):
            pass

        def current(self):
            return sid

        def current_target(self):
            if sid:
                return LOCAL_BASE, sid
            return (LOCAL_BASE, None) if on_web else (None, None)

        def on_kimi_web(self):
            return on_web

    return FakeResolver()


def _prep(adapter, monkeypatch, *, mode, sid="session_1", on_web=True, active=False):
    sent = []
    pasted = []
    notes = []

    async def fake_alive(client, base):
        return True

    async def fake_send(client, base, sid_, text, *, clipboard_image):
        sent.append((base, sid_, text))
        return "running"

    async def fake_turn_active(client, base, sid_):
        return active

    def fake_paste(text, submit, *, steer_session, image_sequence):
        pasted.append((text, submit, steer_session))
        return "ok"

    async def fake_watch(base, sid_):
        return None

    monkeypatch.setattr(adapter, "read_send_mode", lambda: mode)
    monkeypatch.setattr(adapter, "_resolver", _fake_resolver(sid, on_web))
    monkeypatch.setattr(adapter, "_kimi_alive", fake_alive)
    monkeypatch.setattr(adapter, "_send_prompt", fake_send)
    monkeypatch.setattr(adapter._target, "turn_active", fake_turn_active)
    monkeypatch.setattr(adapter, "_paste", fake_paste)
    monkeypatch.setattr(adapter, "_watch_turn", fake_watch)
    monkeypatch.setattr(adapter, "_notify", notes.append)
    adapter._submit_seq.clear()
    adapter._watchers.clear()
    return sent, pasted, notes


def test_fast_existing_session_uses_rest(adapter, monkeypatch):
    sent, pasted, _ = _prep(adapter, monkeypatch, mode="fast")
    reply = asyncio.run(adapter.handle_user_text("你好"))
    assert reply == "已发送。"
    assert sent == [(LOCAL_BASE, "session_1", "你好")]
    assert pasted == []
    assert adapter._submit_seq.get((LOCAL_BASE, "session_1")) == 1


def test_dialog_existing_session_pastes_and_enters(adapter, monkeypatch):
    sent, pasted, _ = _prep(adapter, monkeypatch, mode="dialog")
    reply = asyncio.run(adapter.handle_user_text("带图"))
    assert reply == "已发送。"
    assert sent == []
    assert pasted == [("带图", True, None)]
    assert adapter._submit_seq.get((LOCAL_BASE, "session_1")) == 1


def test_compose_puts_in_box_without_watch(adapter, monkeypatch):
    sent, pasted, _ = _prep(adapter, monkeypatch, mode="compose")
    reply = asyncio.run(adapter.handle_user_text("先别发"))
    assert reply == "已放入输入框。"
    assert sent == []
    assert pasted == [("先别发", False, None)]
    assert adapter._submit_seq == {}
    assert adapter._watchers == set()


def test_dialog_not_foreground_notifies(adapter, monkeypatch):
    sent, pasted, notes = _prep(adapter, monkeypatch, mode="dialog")

    def fake_paste(text, submit, *, steer_session, image_sequence):
        pasted.append((text, submit, steer_session))
        return "not_foreground"

    monkeypatch.setattr(adapter, "_paste", fake_paste)
    reply = asyncio.run(adapter.handle_user_text("你好"))
    assert "没有放入输入框" in reply
    assert sent == []
    assert notes and "Kimi Web" in notes[0]
    assert adapter._submit_seq == {}


def test_dialog_steers_into_active_session(adapter, monkeypatch):
    sent, pasted, _ = _prep(adapter, monkeypatch, mode="dialog", active=True)
    assert asyncio.run(adapter.handle_user_text("补充一点")) == "已插话。"
    assert sent == []
    assert pasted == [("补充一点", True, "session_1")]


def test_kimi_fast_attaches_clipboard_image_without_keywords(adapter, monkeypatch):
    _prep(adapter, monkeypatch, mode="fast")
    image = SimpleNamespace(png=b"clipboard-png", sequence=32)
    clipboard = iter([image, None])
    monkeypatch.setattr(adapter, "read_clipboard_image", lambda: next(clipboard))
    sent = []

    async def send(client, base, sid, text, *, clipboard_image):
        sent.append((text, clipboard_image))
        return "running"

    monkeypatch.setattr(adapter, "_send_prompt", send)
    assert asyncio.run(adapter.handle_user_text("为什么右上角是空的？")) == "已发送。"
    assert asyncio.run(adapter.handle_user_text("继续完善测试")) == "已发送。"
    assert sent == [("为什么右上角是空的？", b"clipboard-png"), ("继续完善测试", None)]


@pytest.mark.parametrize(
    ("activity", "code", "endpoint", "expected"),
    [
        ("idle", 0, "prompts", "running"),
        ("turn", 0, "steer", "steered"),
        ("turn", 40930, "steer", "failed"),
    ],
)
def test_kimi_fast_selects_single_submit_endpoint(activity, code, endpoint, expected):
    from targets.base import ResolvedTarget
    from targets.kimi_web import KimiWebTarget

    requests, notices = [], []
    target = KimiWebTarget(LOCAL_BASE, {}, notices.append)
    resolved = ResolvedTarget("kimi_web", LOCAL_BASE, "session_1")
    path = "/api/v1/sessions/session_1"

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"code": 0, "data": {"activity": activity}})
        data = {"status": "running"} if code == 0 else None
        return httpx.Response(200, json={"code": code, "data": data, "msg": "test"})

    async def send():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await target.submit_fast(client, resolved, "补充一点")

    assert asyncio.run(send()) == expected
    assert requests == [("GET", path), ("POST", f"{path}/{endpoint}")]
    assert bool(notices) == (code != 0)


@pytest.mark.parametrize(("mode", "submit"), [("dialog", True), ("compose", False)])
def test_codex_editor_modes_use_current_editor(adapter, monkeypatch, mode, submit):
    codex = adapter._router.codex
    calls = []

    def paste(text, submit, *, fast, image_sequence):
        calls.append((text, submit, fast))
        assert image_sequence is None
        return "ok"

    monkeypatch.setattr(adapter._router, "choose", lambda: codex)
    monkeypatch.setattr(adapter, "read_send_mode", lambda: mode)
    monkeypatch.setattr(codex, "paste", paste)
    reply = asyncio.run(adapter.handle_user_text("语音验证"))
    assert reply == ("已发送。" if submit else "已放入输入框。")
    assert calls == [("语音验证", submit, False)]


def test_codex_fast_uses_native_queue(adapter, monkeypatch):
    codex = adapter._router.codex
    calls = []
    monkeypatch.setattr(adapter._router, "choose", lambda: codex)
    monkeypatch.setattr(adapter, "read_send_mode", lambda: "fast")

    def submit_fast(text, *, clipboard_png):
        calls.append((text, clipboard_png))
        return "ok"

    monkeypatch.setattr(codex, "submit_fast", submit_fast)
    monkeypatch.setattr(codex, "paste", lambda *_a, **_k: pytest.fail("快速发送不能进入输入框"))
    assert asyncio.run(adapter.handle_user_text("语音验证")) == "已发送。"
    assert calls == [("语音验证", None)]


def test_codex_fast_attaches_clipboard_image_without_keywords(adapter, monkeypatch):
    codex = adapter._router.codex
    image = SimpleNamespace(png=b"clipboard-png", sequence=32)
    calls = []
    monkeypatch.setattr(adapter._router, "choose", lambda: codex)
    monkeypatch.setattr(adapter, "read_send_mode", lambda: "fast")
    monkeypatch.setattr(adapter, "read_clipboard_image", lambda: image)

    def submit_fast(text, *, clipboard_png):
        calls.append((text, clipboard_png))
        return "ok"

    monkeypatch.setattr(codex, "submit_fast", submit_fast)
    monkeypatch.setattr(codex, "paste", lambda *_a, **_k: pytest.fail("不能经输入框重复发送"))
    assert asyncio.run(adapter.handle_user_text("为什么右上角是空的？")) == "已发送。"
    assert calls == [("为什么右上角是空的？", b"clipboard-png")]


def test_codex_queue_result_never_falls_back_to_composer(adapter, monkeypatch):
    from codex_queue import CodexQueueError

    codex = adapter._router.codex
    notes = []
    monkeypatch.setattr(adapter._router, "choose", lambda: codex)
    monkeypatch.setattr(adapter, "read_send_mode", lambda: "fast")
    monkeypatch.setattr(adapter, "_notify", notes.append)
    monkeypatch.setattr(codex, "paste", lambda *_a, **_k: pytest.fail("不能经输入框重复发送"))

    def submit_fast(*_args, **_kwargs):
        raise CodexQueueError("请在 Codex 队列里确认这句话", accepted=True)

    monkeypatch.setattr(codex, "submit_fast", submit_fast)
    assert asyncio.run(adapter.handle_user_text("补充一点")) == "请在 Codex 队列里确认这句话"
    assert notes == ["请在 Codex 队列里确认这句话"]


def test_fast_follows_remote_base(adapter, monkeypatch):
    """地址栏是远端（Tailscale）标签页时，健康检查和 REST 都打到远端 base。"""
    REMOTE = "http://100.91.110.120:58627"

    class RemoteResolver:
        port = 58627

        def refresh(self):
            pass

        def current_target(self):
            return REMOTE, "session_remote-1"

        def on_kimi_web(self):
            return True

    sent = []
    alive_checked = []

    async def fake_alive(client, base):
        alive_checked.append(base)
        return True

    async def fake_send(client, base, sid_, text, *, clipboard_image):
        sent.append((base, sid_, text))
        return "running"

    async def fake_watch(base, sid_):
        return None

    monkeypatch.setattr(adapter, "read_send_mode", lambda: "fast")
    monkeypatch.setattr(adapter, "_resolver", RemoteResolver())
    monkeypatch.setattr(adapter, "_kimi_alive", fake_alive)
    monkeypatch.setattr(adapter, "_send_prompt", fake_send)
    monkeypatch.setattr(adapter, "_watch_turn", fake_watch)
    adapter._submit_seq.clear()
    adapter._watchers.clear()

    reply = asyncio.run(adapter.handle_user_text("远程你好"))
    assert reply == "已发送。"
    assert alive_checked == [REMOTE]
    assert sent == [(REMOTE, "session_remote-1", "远程你好")]
    assert adapter._submit_seq.get((REMOTE, "session_remote-1")) == 1
