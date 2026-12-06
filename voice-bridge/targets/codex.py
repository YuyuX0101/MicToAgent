"""通过 Codex 原生队列直发，或经桌面输入框投递到前台会话。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import PureWindowsPath
from urllib.parse import urlsplit
from uuid import UUID

from codex_queue import CodexQueue, CodexQueueError, bundled_cli_path
from draft_input import (
    NOT_COMPOSER,
    OK,
    _foreground_hwnd,
    _send_keys,
    copy_codex_chat_link,
    paste_into_desktop_composer,
    submit_key_vks,
)
from target_resolver import auto, window_process_path

logger = logging.getLogger("voice-bridge.codex")

_COMPOSER_LABELS = {
    "work with codex", "和 codex 一起工作", "与 codex 一起工作",
    "do anything", "做任何事", "做任何事情",
}
_SEND_LABELS = {"send", "steer", "发送", "插话", "引导"}
_QUEUE_LABELS = {"queue", "排队", "加入队列", "添加到队列"}
_QUEUE_SEND_LABELS = {"steer", "插话", "引导"}
_DRAFT_ONLY = "draft_only"
_DRAFT_PRESENT = "draft_present"
_NO_ACTIVE_COMPOSER = "no_active_composer"
_NO_ACTIVE_THREAD = "no_active_thread"
_QUEUE_UNAVAILABLE = "queue_unavailable"
_QUEUE_PENDING = "queue_pending"


def is_codex_process(image_path: str) -> bool:
    if sys.platform == "darwin":
        normalized = image_path.replace("\\", "/").rstrip("/")
        return (
            normalized.endswith(("/Codex.app", "/ChatGPT.app"))
            or "/Codex.app/Contents/MacOS/" in normalized
            or "/ChatGPT.app/Contents/MacOS/" in normalized
        )
    parts = PureWindowsPath(image_path).parts
    if len(parts) < 4:
        return False
    root, package, app, exe = (part.lower() for part in parts[-4:])
    return (
        root == "windowsapps"
        and package.startswith("openai.codex_")
        and app == "app"
        and exe in {"chatgpt.exe", "codex.exe"}
    )


def thread_id_from_link(link: str) -> str | None:
    """只接受 Codex 桌面端复制的本地会话链接。"""
    try:
        url = urlsplit(link.strip())
        if (url.scheme, url.netloc) != ("codex", "threads") or url.query or url.fragment:
            return None
        value = url.path.removeprefix("/")
        thread_id = str(UUID(value))
    except ValueError:
        return None
    return thread_id if value.lower() == thread_id else None


def _queued_group(hwnd: int, position: int, text: str):
    if auto is None or not hwnd:
        return None
    window = auto.ControlFromHandle(hwnd)
    normalized = " ".join(text.split())
    marker = f"{position}: "
    matches = []
    for item, _ in auto.WalkControl(window, maxDepth=64):
        if item.ControlTypeName != "GroupControl" or item.IsOffscreen:
            continue
        name = item.Name.strip()
        if marker not in name:
            continue
        preview = name.rsplit(marker, 1)[1]
        truncated = preview.endswith("…")
        if truncated:
            preview = preview[:-1]
        if preview and (normalized == preview or truncated and normalized.startswith(preview)):
            matches.append(item)
    return matches[0] if len(matches) == 1 else None


def _queued_action(group):
    control = group
    for _ in range(6):
        if control is None:
            break
        buttons = [
            item
            for item, _ in auto.WalkControl(control, maxDepth=8)
            if item.ControlTypeName == "ButtonControl" and item.IsEnabled
            and not item.IsOffscreen and item.Name.strip().casefold() in _QUEUE_SEND_LABELS
        ]
        if buttons:
            return buttons[0] if len(buttons) == 1 else None
        control = control.GetParentControl()
    return None


def _invoke_queued(hwnd: int, thread_id: str, position: int, text: str) -> str:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if _foreground_hwnd() != hwnd:
            return _QUEUE_PENDING
        if sys.platform == "darwin":
            from mac_accessibility import press, queued_action

            try:
                action = queued_action(position, text)
                if action is not None:
                    if copy_codex_chat_link(hwnd, thread_id_from_link) != thread_id:
                        return _QUEUE_PENDING
                    if not press(action):
                        return _QUEUE_PENDING
                    logger.info("已触发本次 Codex 队列项的原生插话操作")
                    return OK
            except Exception:
                logger.debug("Codex 队列项插话操作不可用", exc_info=True)
                return _QUEUE_PENDING
            time.sleep(0.05)
            continue
        try:
            group = _queued_group(hwnd, position, text)
            action = _queued_action(group) if group is not None else None
            if action is not None:
                if _foreground_hwnd() != hwnd:
                    return _QUEUE_PENDING
                if copy_codex_chat_link(hwnd, thread_id_from_link) != thread_id:
                    return _QUEUE_PENDING
                pattern = action.GetInvokePattern()
                if not pattern:
                    return _QUEUE_PENDING
                pattern.Invoke()
                logger.info("已触发本次 Codex 队列项的原生插话操作")
                return OK
        except Exception:
            logger.debug("Codex 队列项插话操作不可用", exc_info=True)
            return _QUEUE_PENDING
        time.sleep(0.05)
    return _QUEUE_PENDING


def _is_composer(control) -> bool:
    return bool(
        control and control.ControlTypeName == "EditControl" and control.IsEnabled
        and control.Name.strip().casefold() in _COMPOSER_LABELS
        and ("ProseMirror" in control.ClassName.split() or control.AutomationId == "pending-home-input")
    )


def _composer(hwnd: int):
    if sys.platform == "darwin":
        from mac_accessibility import find_composer, focused_composer_element

        return focused_composer_element(_COMPOSER_LABELS) or find_composer(_COMPOSER_LABELS)
    if auto is None or not hwnd:
        return None
    control = auto.GetFocusedControl()
    if not _is_composer(control):
        return None
    # Codex 的渲染器 HWND 可属于独立的 Electron 容器。
    # 沿 UIA 树找到真正的前台窗口，而不是用渲染器的 Win32 根句柄。
    ancestor = control
    for _ in range(64):
        if ancestor is None:
            break
        if ancestor.NativeWindowHandle == hwnd:
            return control
        ancestor = ancestor.GetParentControl()
    return None


def _ax_identity(node) -> tuple:
    return node.role, node.name, node.frame


def _prepare_fast(hwnd: int) -> str | None:
    """只在当前 Codex 窗口寻找唯一可见的主输入框。"""
    if sys.platform == "darwin":
        from mac_accessibility import focus_element

        node = _composer(hwnd)
        if node is None or _foreground_hwnd() != hwnd:
            return NOT_COMPOSER
        draft = node.value.strip()
        if draft and draft != node.name:
            return _DRAFT_PRESENT
        return None if focus_element(node) else NOT_COMPOSER
    if auto is None or not hwnd:
        return NOT_COMPOSER
    try:
        control = _composer(hwnd)
        if control is None:
            window = auto.ControlFromHandle(hwnd)
            for item, _ in auto.WalkControl(window, maxDepth=64):
                if _is_composer(item) and not item.IsOffscreen:
                    if control is not None:
                        return NOT_COMPOSER
                    control = item
        if control is None or _foreground_hwnd() != hwnd:
            return NOT_COMPOSER
        value = control.GetValuePattern()
        if value is None:
            return NOT_COMPOSER
        draft = (value.Value or "").strip()
        # Chromium 的 ValuePattern 会把 ProseMirror 的空白占位节点算进文本。
        first_child = control.GetFirstChildControl()
        placeholder = (
            draft == control.Name and first_child is not None
            and "placeholder" in first_child.ClassName.split()
        )
        if draft and not placeholder:
            return _DRAFT_PRESENT
        if not control.HasKeyboardFocus and not control.SetFocus():
            return NOT_COMPOSER
        identity = tuple(control.GetRuntimeId())
        deadline = time.monotonic() + 0.2
        while _foreground_hwnd() == hwnd:
            if _focus_identity(hwnd) == identity:
                return None
            if time.monotonic() >= deadline:
                break
            time.sleep(0.02)
    except Exception:
        logger.debug("无法定位 Codex 主输入框", exc_info=True)
    return NOT_COMPOSER


def _focus_identity(hwnd: int) -> tuple | None:
    if sys.platform == "darwin":
        from mac_accessibility import focused_composer_element

        node = focused_composer_element(_COMPOSER_LABELS)
        return _ax_identity(node) if node is not None else None
    try:
        control = _composer(hwnd)
        if control:
            return tuple(control.GetRuntimeId())
    except Exception:
        logger.debug("无法读取 Codex 输入框焦点", exc_info=True)
    return None


def _submit(hwnd: int, identity: tuple) -> str:
    """按编辑器旁的发送操作；排队时走单次插话快捷键。"""
    if sys.platform == "darwin":
        from mac_accessibility import composer_submit, press

        try:
            node = _composer(hwnd)
            action = composer_submit(node, _SEND_LABELS, _QUEUE_LABELS) if node else None
            if action is None:
                return _DRAFT_ONLY
            if _foreground_hwnd() != hwnd or _focus_identity(hwnd) != identity:
                return NOT_COMPOSER
            name = action.name.strip().casefold()
            if name in _QUEUE_LABELS:
                _send_keys(*submit_key_vks("ctrl+shift+enter"))
            elif not press(action):
                return _DRAFT_ONLY
            logger.info("已触发 Codex 发送操作（%s）", name)
            return OK
        except Exception:
            logger.debug("Codex 发送操作不可用", exc_info=True)
            return _DRAFT_ONLY
    try:
        control = _composer(hwnd)
        for _ in range(4):
            if not control:
                break
            control = control.GetParentControl()
            if not control:
                break
            buttons = [
                (item, name)
                for item, _ in auto.WalkControl(control, maxDepth=4)
                if item.ControlTypeName == "ButtonControl" and item.IsEnabled
                and (name := item.Name.strip().casefold()) in (_SEND_LABELS | _QUEUE_LABELS)
            ]
            if not buttons:
                continue
            if len(buttons) != 1:
                break
            if _foreground_hwnd() != hwnd or _focus_identity(hwnd) != identity:
                return NOT_COMPOSER
            button, name = buttons[0]
            if name in _QUEUE_LABELS:
                _send_keys(*submit_key_vks("ctrl+shift+enter"))
            else:
                pattern = button.GetInvokePattern()
                if not pattern:
                    break
                pattern.Invoke()
            logger.info("已触发 Codex 发送操作（%s）", name)
            return OK
    except Exception:
        logger.debug("Codex 发送操作不可用", exc_info=True)
    return _DRAFT_ONLY


class CodexTarget:
    name = "codex"

    def is_foreground(self) -> bool:
        return is_codex_process(window_process_path(_foreground_hwnd()))

    def submit_fast(self, text: str, *, clipboard_png: bytes | None = None) -> str:
        hwnd = _foreground_hwnd()
        image_path = window_process_path(hwnd)
        if not is_codex_process(image_path):
            return NOT_FOREGROUND
        thread_id = copy_codex_chat_link(hwnd, thread_id_from_link)
        if thread_id is None:
            return _NO_ACTIVE_THREAD
        cli_path = bundled_cli_path(image_path)
        if cli_path is None:
            return _QUEUE_UNAVAILABLE
        accepted = False
        try:
            with CodexQueue(cli_path) as queue:
                item = queue.enqueue(thread_id, text, clipboard_png)
                accepted = True
                logger.info("Codex 队列已接收消息，位置=%s", item.position)
                if item.position is None:
                    return OK
                if _invoke_queued(hwnd, thread_id, item.position, text) != OK:
                    return _QUEUE_PENDING
                deadline = time.monotonic() + 3
                while True:
                    try:
                        pending = queue.contains(thread_id, item.id)
                    except CodexQueueError as exc:
                        raise CodexQueueError(
                            "语音已触发 Codex 插话，但未能确认回执，请检查该条消息",
                            accepted=True,
                        ) from exc
                    if not pending:
                        return OK
                    if time.monotonic() >= deadline:
                        return _QUEUE_PENDING
                    time.sleep(0.1)
        except CodexQueueError:
            raise
        except Exception as exc:
            logger.debug("Codex 原生队列直发失败", exc_info=True)
            raise CodexQueueError(
                "语音已进入 Codex 队列，但自动插话失败，请检查该条消息"
                if accepted else "Codex 原生队列直发失败，语音没有发出去",
                accepted=accepted,
            ) from exc

    def paste(
        self, text: str, submit: bool, *, fast: bool, image_sequence: int | None = None,
    ) -> str:
        result = paste_into_desktop_composer(
            text, submit, foreground_ok=self.is_foreground,
            focus_identity=_focus_identity, submit_action=_submit,
            include_image=image_sequence is not None, image_sequence=image_sequence,
            prepare_focus=_prepare_fast if fast else None,
        )
        return _NO_ACTIVE_COMPOSER if fast and result == NOT_COMPOSER else result

    def panel_state(self) -> dict:
        return {
            "session_id": None,
            "target_base": None,
            "session_title": "",
            "workspace": "",
            "on_kimi_web": False,
            "target": "away",
        }


PASTE_NOTICES = {
    "not_foreground": "请先切到 Codex 桌面版再说话",
    "not_composer": "请把光标放在 Codex 当前会话的输入框，再说话",
    _DRAFT_ONLY: "语音已放入 Codex 输入框，请在会话中手动发送",
    _DRAFT_PRESENT: "Codex 输入框已有草稿，请先处理草稿再快速发送",
    _NO_ACTIVE_COMPOSER: "没有找到可用的 Codex 会话输入框，请打开想说话的会话",
    _NO_ACTIVE_THREAD: "没有读到当前 Codex 会话，请打开已有会话，并保留 Ctrl+Alt+L 复制链接快捷键",
    _QUEUE_UNAVAILABLE: "没有找到当前 Codex 自带的队列接口，语音没有发出去",
    _QUEUE_PENDING: "语音已在 Codex 队列中；若没有自动插话，请点该条消息的“插话/Steer”，不要重复发送",
}
