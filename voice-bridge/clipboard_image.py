"""读取剪贴板中的单张图片，供语音随附发送。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

import ctypes
import io
import logging
import sys
from ctypes import wintypes
from dataclasses import dataclass

from PIL import Image, ImageGrab

logger = logging.getLogger("voice-bridge.clipboard")

_CF_UNICODETEXT = 13
_CF_HDROP = 15


@dataclass(frozen=True)
class ClipboardImage:
    png: bytes
    sequence: int


def clipboard_sequence() -> int | None:
    if sys.platform == "darwin":
        from AppKit import NSPasteboard

        return int(NSPasteboard.generalPasteboard().changeCount())
    if not hasattr(ctypes, "windll"):
        return None
    get_sequence = ctypes.windll.user32.GetClipboardSequenceNumber
    get_sequence.restype = wintypes.DWORD
    return get_sequence() or None


def _read_darwin_clipboard_image(sequence: int) -> ClipboardImage | None:
    from AppKit import (
        NSFilenamesPboardType,
        NSFilesPromisePboardType,
        NSPasteboard,
        NSPasteboardTypeJPEG,
        NSPasteboardTypePNG,
        NSPasteboardTypeTIFF,
        NSStringPboardType,
    )

    board = NSPasteboard.generalPasteboard()
    types = set(board.types())
    if types.intersection({NSStringPboardType, NSFilenamesPboardType, NSFilesPromisePboardType, "public.file-url", "public.html", "public.rtf"}):
        return None
    data = (
        board.dataForType_(NSPasteboardTypePNG)
        or board.dataForType_(NSPasteboardTypeTIFF)
        or board.dataForType_(NSPasteboardTypeJPEG)
    )
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(bytes(data))) as image, io.BytesIO() as buffer:
            if getattr(image, "n_frames", 1) != 1 or clipboard_sequence() != sequence:
                return None
            if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
                with image.convert("RGBA") as converted:
                    converted.save(buffer, format="PNG")
            else:
                image.save(buffer, format="PNG")
            if clipboard_sequence() != sequence:
                return None
            return ClipboardImage(buffer.getvalue(), sequence)
    except (OSError, ValueError, Image.DecompressionBombError):
        logger.debug("无法读取 macOS 剪贴板图片", exc_info=True)
        return None


def read_clipboard_image() -> ClipboardImage | None:
    """同一个剪贴板快照须是单帧图片，忽略文字和文件列表。"""
    sequence = clipboard_sequence()
    if sequence is None:
        return None
    if sys.platform == "darwin":
        return _read_darwin_clipboard_image(sequence)
    user32 = ctypes.windll.user32
    if user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return None
    if user32.IsClipboardFormatAvailable(_CF_HDROP):
        return None
    try:
        image = ImageGrab.grabclipboard()
        if not isinstance(image, Image.Image):
            return None
        with image, io.BytesIO() as buffer:
            if getattr(image, "n_frames", 1) != 1 or clipboard_sequence() != sequence:
                return None
            # Clipboard DIB/PNG 通常是 RGB/RGBA。其余颜色空间统一编码为 PNG。
            if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
                with image.convert("RGBA") as converted:
                    converted.save(buffer, format="PNG")
            else:
                image.save(buffer, format="PNG")
            return ClipboardImage(buffer.getvalue(), sequence)
    except (OSError, ValueError, Image.DecompressionBombError):
        logger.debug("无法读取剪贴板图片", exc_info=True)
        return None
