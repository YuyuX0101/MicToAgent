"""Kimi Web 图片和识别文字在同一次提交中投递。"""

import asyncio
import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

VOICE_BRIDGE = Path(__file__).resolve().parent.parent / "voice-bridge"
sys.path.insert(0, str(VOICE_BRIDGE))

from targets.base import ResolvedTarget
from targets.kimi_web import KimiWebTarget


@pytest.mark.parametrize(
    ("activity", "endpoint", "response_code", "result"),
    [
        ("idle", "prompts", 0, "running"),
        ("turn", "steer", 0, "steered"),
        ("turn", "steer", 40930, "failed"),
    ],
)
def test_clipboard_image_sent_once_with_text(activity, endpoint, response_code, result):
    base = "http://127.0.0.1:58627"
    session_path = "/api/v1/sessions/selected"
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8"
        "AAwMCAO+a1ioAAAAASUVORK5CYII="
    )
    message = "看一下这张截图。"
    requests = []
    notices = []

    def respond(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"code": 0, "data": {"activity": activity}})
        if response_code:
            return httpx.Response(200, json={
                "code": response_code, "data": None, "msg": "已无运行中的回合",
            })
        return httpx.Response(200, json={"code": 0, "data": {"status": "running"}})

    async def submit():
        target = KimiWebTarget(base, {}, notices.append)
        resolved = ResolvedTarget("kimi_web", base, "selected")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await target.submit_fast(client, resolved, message, clipboard_image=png)

    assert asyncio.run(submit()) == result
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", session_path),
        ("POST", f"{session_path}/{endpoint}"),
    ]
    text_part, image_part = json.loads(requests[-1].content)["content"]
    assert text_part == {"type": "text", "text": message}
    assert image_part["type"] == "image"
    assert image_part["name"] == "clipboard.png"
    assert image_part["source"]["kind"] == "base64"
    assert image_part["source"]["media_type"] == "image/png"
    assert base64.b64decode(image_part["source"]["data"]) == png
    assert bool(notices) == bool(response_code)
