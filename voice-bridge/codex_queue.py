"""通过 Codex 自带的实验性队列接口提交文字和单张图片。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

import base64
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from platform_compat import popen_kwargs

logger = logging.getLogger("voice-bridge.codex-queue")


class CodexQueueError(RuntimeError):
    def __init__(
        self, message: str, *, accepted: bool = False, indeterminate: bool = False,
    ) -> None:
        super().__init__(message)
        self.accepted = accepted
        self.indeterminate = indeterminate


@dataclass(frozen=True)
class QueuedMessage:
    id: str
    position: int | None


def bundled_cli_path(image_path: str) -> Path | None:
    override = os.environ.get("CODEX_CLI")
    if override:
        candidate = Path(override).expanduser()
        return candidate if candidate.is_file() else None
    if not image_path:
        return None
    if sys.platform == "darwin":
        source = Path(image_path)
        if ".app" in str(source):
            bundle = source
            while bundle.name and bundle.suffix != ".app" and bundle.parent != bundle:
                bundle = bundle.parent
            if bundle.suffix == ".app":
                for candidate in (
                    bundle / "Contents" / "Resources" / "codex",
                    bundle / "Contents" / "Resources" / "codex-cli",
                    bundle / "Contents" / "Resources" / "bin" / "codex",
                ):
                    if candidate.is_file():
                        return candidate
        discovered = shutil.which("codex")
        return Path(discovered) if discovered else None
    candidate = Path(image_path).parent / "resources" / "codex.exe"
    return candidate if candidate.is_file() else None


class CodexQueue:
    """每次调用使用独立 stdio 核心，只写队列，不恢复或接管会话。"""

    def __init__(self, cli_path: Path, timeout_sec: float = 15) -> None:
        self._cli_path = cli_path
        self._timeout = timeout_sec
        self._proc: subprocess.Popen | None = None
        self._events: queue.Queue[dict | None] = queue.Queue()
        self._request_id = 0

    def __enter__(self) -> CodexQueue:
        try:
            self._start()
            return self
        except Exception:
            self.close()
            raise

    def __exit__(self, *_args) -> None:
        self.close()

    def _start(self) -> None:
        try:
            self._proc = subprocess.Popen(
                [str(self._cli_path), "app-server", "--stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **popen_kwargs(),
            )
        except OSError as exc:
            raise CodexQueueError("无法启动 Codex 原生队列接口，语音没有发出去") from exc
        threading.Thread(
            target=self._read_stdout, args=(self._proc.stdout,),
            name="codex-queue-stdout", daemon=True,
        ).start()
        threading.Thread(
            target=self._drain_stderr, args=(self._proc.stderr,),
            name="codex-queue-stderr", daemon=True,
        ).start()
        self._request(
            "initialize",
            {
                "clientInfo": {
                    "name": "mictoagent",
                    "title": "MicToAgent",
                    "version": "0.1.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        )
        self._send({"method": "initialized", "params": {}})

    def _read_stdout(self, stream) -> None:
        try:
            for line in iter(stream.readline, ""):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    self._events.put(event)
        except (OSError, ValueError):
            pass
        self._events.put(None)

    def _drain_stderr(self, stream) -> None:
        try:
            for _ in iter(stream.readline, ""):
                pass
        except (OSError, ValueError):
            pass

    def _send(self, message: dict) -> None:
        self._proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _request(self, method: str, params: dict) -> dict:
        if self._proc is None or self._proc.poll() is not None:
            raise CodexQueueError("Codex 原生队列接口没有运行")
        self._request_id += 1
        request_id = self._request_id
        try:
            self._send({"method": method, "id": request_id, "params": params})
        except (OSError, ValueError) as exc:
            raise CodexQueueError(
                "Codex 队列提交结果不明，请在会话里确认，避免重复发送",
                indeterminate=method == "thread/queue/add",
            ) from exc
        deadline = time.monotonic() + self._timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexQueueError(
                    "Codex 队列提交超时，请在会话里确认，避免重复发送",
                    indeterminate=method == "thread/queue/add",
                )
            try:
                event = self._events.get(timeout=remaining)
            except queue.Empty as exc:
                raise CodexQueueError(
                    "Codex 队列提交超时，请在会话里确认，避免重复发送",
                    indeterminate=method == "thread/queue/add",
                ) from exc
            if event is None:
                raise CodexQueueError(
                    "Codex 队列连接已断开，请在会话里确认，避免重复发送",
                    indeterminate=method == "thread/queue/add",
                )
            if event.get("id") != request_id:
                continue
            if "error" in event:
                logger.debug("Codex %s 返回错误: %s", method, event["error"])
                raise CodexQueueError("Codex 没有收下这句话，快速发送未执行")
            result = event.get("result")
            if not isinstance(result, dict):
                raise CodexQueueError("Codex 队列返回了无法识别的结果")
            return result

    def enqueue(self, thread_id: str, text: str, clipboard_png: bytes | None) -> QueuedMessage:
        content = [{"type": "text", "text": text, "text_elements": []}]
        if clipboard_png is not None:
            encoded = base64.b64encode(clipboard_png).decode("ascii")
            content.append({"type": "image", "url": f"data:image/png;base64,{encoded}"})
        result = self._request(
            "thread/queue/add",
            {
                "threadId": thread_id,
                "input": content,
                "clientUserMessageId": str(uuid.uuid4()),
            },
        )
        submission = result.get("queuedSubmission")
        if not isinstance(submission, dict) or not submission.get("id"):
            raise CodexQueueError("Codex 队列回执缺少消息 ID，请检查会话", accepted=True)
        item = QueuedMessage(str(submission["id"]), None)
        try:
            position = self._position(thread_id, item.id)
        except CodexQueueError as exc:
            raise CodexQueueError(
                "语音已进入 Codex 队列，但未能读取队列位置，请在该条消息上点插话",
                accepted=True,
            ) from exc
        return QueuedMessage(item.id, position)

    def contains(self, thread_id: str, queued_id: str) -> bool:
        return self._position(thread_id, queued_id) is not None

    def _position(self, thread_id: str, queued_id: str) -> int | None:
        cursor = None
        seen_cursors = set()
        position = 0
        while True:
            params = {"threadId": thread_id, "limit": 100}
            if cursor is not None:
                params["cursor"] = cursor
            result = self._request("thread/queue/list", params)
            data = result.get("data")
            if not isinstance(data, list):
                raise CodexQueueError("Codex 队列返回了无法识别的列表", accepted=True)
            for submission in data:
                position += 1
                if isinstance(submission, dict) and submission.get("id") == queued_id:
                    return position
            cursor = result.get("nextCursor")
            if cursor is None:
                return None
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise CodexQueueError("Codex 队列分页结果异常", accepted=True)
            seen_cursors.add(cursor)

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            try:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    logger.debug("Codex 队列进程未能退出", exc_info=True)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
