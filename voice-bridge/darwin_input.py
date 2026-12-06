"""macOS 键盘与 NSPasteboard 后端（仅由 draft_input 调用）。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

from AppKit import (
    NSPasteboard,
    NSPasteboardTypePNG,
    NSPasteboardTypeTIFF,
    NSStringPboardType,
)


def clipboard_sequence() -> int:
    return int(NSPasteboard.generalPasteboard().changeCount())


def format_count() -> int:
    return len(NSPasteboard.generalPasteboard().types())


def snapshot_clipboard() -> list[tuple[str, bytes]]:
    board = NSPasteboard.generalPasteboard()
    snapshot = []
    for kind in board.types():
        data = board.dataForType_(kind)
        if data is not None:
            snapshot.append((str(kind), bytes(data)))
    return snapshot


def snapshot_has_image(snapshot: list[tuple[str, bytes]]) -> bool:
    image_types = {str(NSPasteboardTypePNG), str(NSPasteboardTypeTIFF), "public.jpeg"}
    return any(kind in image_types or "image" in kind.lower() for kind, _ in snapshot)


def free_clipboard_snapshot(_snapshot) -> None:
    return


def restore_clipboard(snapshot, *, expected_sequence: int | None = None) -> None:
    board = NSPasteboard.generalPasteboard()
    if expected_sequence is not None and clipboard_sequence() != expected_sequence:
        return
    board.clearContents()
    for kind, data in snapshot:
        board.setData_forType_(data, kind)


def set_clipboard_text(text: str) -> bool:
    board = NSPasteboard.generalPasteboard()
    board.clearContents()
    return bool(board.setString_forType_(text, NSStringPboardType))


def read_clipboard_text() -> str | None:
    return NSPasteboard.generalPasteboard().stringForType_(NSStringPboardType)


def send_keys(*vks: int) -> None:
    from pynput.keyboard import Controller, Key, KeyCode

    key_map = {
        0x11: Key.cmd,
        0x10: Key.shift,
        0x12: Key.alt,
        0x56: KeyCode(char="v"),
        0x53: KeyCode(char="s"),
        0x4C: KeyCode(char="l"),
        0x0D: Key.enter,
    }
    keys = [key_map[vk] for vk in vks]
    controller = Controller()
    for key in keys:
        controller.press(key)
    for key in reversed(keys):
        controller.release(key)
