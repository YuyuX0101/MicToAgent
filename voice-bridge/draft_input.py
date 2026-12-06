"""把语音文字粘贴进 Kimi Code Web 输入框。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors

不激活浏览器、不代点输入框。键只打给当前前台：调用方必须保证用户正看着
Kimi Web 且光标已在输入框里。否则返回错误码，由适配器弹系统通知，
不重试（语音提交非幂等）。

剪贴板里若已有图片，先 Ctrl+V 把图贴进输入框，再写入识别文字并粘贴，
最后尽量恢复发送前的剪贴板。submit=True 时再回车发出；False 则停在输入框。
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable
from ctypes import wintypes

from clipboard_image import clipboard_sequence
from target_resolver import auto, foreground_kimi_state, foreground_window_id

logger = logging.getLogger("voice-bridge.draft")

_HAS_WIN = hasattr(ctypes, "windll")
_HAS_DARWIN = sys.platform == "darwin"

_CF_BITMAP = 2
_CF_DIB = 8
_CF_DIBV5 = 17
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_VK_CONTROL = 0x11
_VK_SHIFT = 0x10
_VK_ALT = 0x12
_VK_V = 0x56
_VK_S = 0x53
_VK_L = 0x4C
_VK_RETURN = 0x0D
_KEYEVENTF_KEYUP = 0x0002
_GA_ROOT = 2
_IMAGE_BITMAP = 0
_LR_CREATEDIBSECTION = 0x2000
_TOOLBAR_PX = 90

# 测试可把间隔改成 0
_IMAGE_SETTLE_SEC = 0.25
_KEY_GAP_SEC = 0.05

_OMNIBOX_HINTS = (
    "address",
    "search bar",
    "omnibox",
    "地址",
    "搜索栏",
    "网站搜索",
    "address and search",
)

# 发送键（dsh.submit_key 可配；DSH 输入框 Enter 语义待实测确认，默认 enter）
_SUBMIT_KEYS = {
    "enter": (_VK_RETURN,),
    "ctrl+enter": (_VK_CONTROL, _VK_RETURN),
    "shift+enter": (_VK_SHIFT, _VK_RETURN),
    "ctrl+shift+enter": (_VK_CONTROL, _VK_SHIFT, _VK_RETURN),
}


def submit_key_vks(submit_key: str | None) -> tuple[int, ...]:
    """发送键名 → 虚拟键序列；未知键名回退 enter。"""
    return _SUBMIT_KEYS.get((submit_key or "enter").lower(), (_VK_RETURN,))

OK = "ok"
NOT_FOREGROUND = "not_foreground"
NOT_COMPOSER = "not_composer"
CLIPBOARD = "clipboard"
UNAVAILABLE = "unavailable"

PASTE_NOTICES = {
    NOT_FOREGROUND: "请先切到 Kimi Web 再说话",
    NOT_COMPOSER: "请先点一下输入框再说话",
    CLIPBOARD: "没能写入剪贴板，语音没有进输入框",
    UNAVAILABLE: "当前环境无法粘贴到输入框",
}


def is_composer_focus(
    *,
    control_type: str,
    name: str,
    top_inset: int,
    control_height: int,
    window_height: int,
    browser: bool = True,
) -> bool:
    """根据 UIA 焦点控件判断是不是输入框（不是地址栏、不是整页文档）。
    browser=False（Electron 等无地址栏应用）跳过 omnibox 关键词和
    顶部工具栏距离这两项浏览器特异检查。"""
    if browser:
        name_l = (name or "").lower()
        if any(hint in name_l for hint in _OMNIBOX_HINTS):
            return False
        if top_inset < _TOOLBAR_PX:
            return False
    ct = (control_type or "").lower()
    if "edit" in ct or "combobox" in ct:
        return True
    if "document" in ct:
        if window_height and control_height > window_height * 0.75:
            return False
        return True
    if "custom" in ct:
        if 40 <= control_height <= 420:
            return True
    return False


def _send_keys(*vks: int) -> None:
    if _HAS_DARWIN:
        from darwin_input import send_keys

        send_keys(*vks)
        return
    user32 = ctypes.windll.user32
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def _png_format() -> int:
    return ctypes.windll.user32.RegisterClipboardFormatW("PNG")


def _open_clipboard() -> bool:
    user32 = ctypes.windll.user32
    for _ in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _dup_hglobal(handle: int) -> int | None:
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    size = kernel32.GlobalSize(handle)
    if not size:
        return None
    newh = kernel32.GlobalAlloc(_GMEM_MOVEABLE, size)
    if not newh:
        return None
    src = kernel32.GlobalLock(handle)
    dst = kernel32.GlobalLock(newh)
    if not src or not dst:
        if src:
            kernel32.GlobalUnlock(handle)
        if dst:
            kernel32.GlobalUnlock(newh)
        kernel32.GlobalFree(newh)
        return None
    ctypes.memmove(dst, src, size)
    kernel32.GlobalUnlock(handle)
    kernel32.GlobalUnlock(newh)
    return int(newh)


def _snapshot_clipboard() -> list[tuple[int, int]] | list[tuple[str, bytes]]:
    """复制当前剪贴板内容，Windows 返回句柄，macOS 返回类型与数据。"""
    if _HAS_DARWIN:
        from darwin_input import snapshot_clipboard

        return snapshot_clipboard()
    if not _HAS_WIN:
        return []
    user32 = ctypes.windll.user32
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.CopyImage.argtypes = (
        wintypes.HANDLE, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
    )
    user32.CopyImage.restype = wintypes.HANDLE
    if not _open_clipboard():
        return []
    snap: list[tuple[int, int]] = []
    try:
        fmt = 0
        saw_dib = False
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            handle = user32.GetClipboardData(fmt)
            if not handle:
                continue
            copied = None
            if fmt == _CF_BITMAP:
                if saw_dib:
                    continue
                copied = user32.CopyImage(
                    handle, _IMAGE_BITMAP, 0, 0, _LR_CREATEDIBSECTION
                )
            else:
                copied = _dup_hglobal(handle)
                if fmt in (_CF_DIB, _CF_DIBV5) and copied:
                    saw_dib = True
            if copied:
                snap.append((fmt, int(copied)))
        return snap
    except Exception:
        logger.debug("剪贴板快照失败", exc_info=True)
        _free_clipboard_snapshot(snap)
        return []
    finally:
        user32.CloseClipboard()


def _snapshot_has_image(snap) -> bool:
    if _HAS_DARWIN:
        from darwin_input import snapshot_has_image

        return snapshot_has_image(snap)
    png = _png_format() if _HAS_WIN else 0
    return any(fmt in (_CF_BITMAP, _CF_DIB, _CF_DIBV5, png) for fmt, _ in snap)


def _free_clipboard_snapshot(snap) -> None:
    if _HAS_DARWIN:
        from darwin_input import free_clipboard_snapshot

        free_clipboard_snapshot(snap)
        return
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    gdi32 = ctypes.windll.gdi32
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    for fmt, handle in snap:
        if fmt == _CF_BITMAP:
            gdi32.DeleteObject(handle)
        else:
            kernel32.GlobalFree(handle)


def _restore_clipboard(snap, *, expected_sequence: int | None = None) -> None:
    if _HAS_DARWIN:
        from darwin_input import restore_clipboard

        restore_clipboard(snap, expected_sequence=expected_sequence)
        return
    if not _HAS_WIN:
        return
    user32 = ctypes.windll.user32
    if not _open_clipboard():
        _free_clipboard_snapshot(snap)
        return
    try:
        if expected_sequence is not None and clipboard_sequence() != expected_sequence:
            _free_clipboard_snapshot(snap)
            return
        if not user32.EmptyClipboard():
            _free_clipboard_snapshot(snap)
            return
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        for fmt, handle in snap:
            if not user32.SetClipboardData(fmt, handle):
                _free_clipboard_snapshot([(fmt, handle)])
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str) -> bool:
    if _HAS_DARWIN:
        from darwin_input import set_clipboard_text

        return set_clipboard_text(text)
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    data = text.encode("utf-16-le") + b"\x00\x00"
    if not _open_clipboard():
        return False
    try:
        hglob = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not hglob:
            return False
        ptr = kernel32.GlobalLock(hglob)
        if not ptr:
            kernel32.GlobalFree(hglob)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(hglob)
        if user32.EmptyClipboard() and user32.SetClipboardData(_CF_UNICODETEXT, hglob):
            return True
        kernel32.GlobalFree(hglob)
        return False
    finally:
        user32.CloseClipboard()


def _read_clipboard_text() -> str | None:
    if _HAS_DARWIN:
        from darwin_input import read_clipboard_text

        return read_clipboard_text()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return None
        n_chars = min(kernel32.GlobalSize(handle) // ctypes.sizeof(ctypes.c_wchar), 512)
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr, n_chars).split("\x00", 1)[0]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def copy_codex_chat_link(hwnd: int, parse: Callable[[str], str | None]) -> str | None:
    """用 Codex 的复制链接快捷键读取会话，并按剪贴板序号恢复原内容。"""
    if not (_HAS_WIN or _HAS_DARWIN) or not hwnd or _foreground_hwnd() != hwnd:
        return None
    initial = clipboard_sequence()
    if initial is None:
        return None
    snap = _snapshot_clipboard()
    copied_sequence = None
    try:
        if clipboard_sequence() != initial or _foreground_hwnd() != hwnd:
            return None
        if not snap:
            if _HAS_DARWIN:
                from darwin_input import format_count

                if format_count():
                    return None
            elif ctypes.windll.user32.CountClipboardFormats():
                return None
        _send_keys(_VK_CONTROL, _VK_ALT, _VK_L)
        deadline = time.monotonic() + 0.65
        while time.monotonic() < deadline and _foreground_hwnd() == hwnd:
            changed = clipboard_sequence()
            if changed is not None and changed != initial:
                value = _read_clipboard_text()
                identifier = parse(value) if value else None
                if identifier and clipboard_sequence() == changed:
                    copied_sequence = changed
                    return identifier if _foreground_hwnd() == hwnd else None
            time.sleep(0.02)
        return None
    finally:
        if copied_sequence is not None:
            _restore_clipboard(snap, expected_sequence=copied_sequence)
        else:
            _free_clipboard_snapshot(snap)


def _rect_wh(rect) -> tuple[int, int, int]:
    """返回 (top, height, window-like height helper)."""
    top = int(getattr(rect, "top", 0) or 0)
    bottom = int(getattr(rect, "bottom", 0) or 0)
    if hasattr(rect, "height") and callable(rect.height):
        height = int(rect.height())
    else:
        height = max(0, bottom - top)
    return top, height, height


def _control_root_hwnd(ctrl) -> int:
    user32 = ctypes.windll.user32
    hwnd = 0
    cur = ctrl
    for _ in range(24):
        if cur is None:
            break
        try:
            hwnd = int(cur.NativeWindowHandle or 0)
        except Exception:
            hwnd = 0
        if hwnd:
            break
        try:
            cur = cur.GetParentControl()
        except Exception:
            break
    if not hwnd:
        return 0
    root = user32.GetAncestor(hwnd, _GA_ROOT)
    return int(root or hwnd)


def _composer_focused(fg_hwnd: int, browser: bool = True) -> bool:
    if _HAS_DARWIN:
        from mac_accessibility import focused_composer

        return focused_composer(browser=browser)
    if auto is None or not fg_hwnd:
        return False
    try:
        focused = auto.GetFocusedControl()
    except Exception:
        return False
    if not focused:
        return False
    root = _control_root_hwnd(focused)
    if root and root != fg_hwnd:
        return False
    try:
        win = auto.ControlFromHandle(fg_hwnd)
        wr = win.BoundingRectangle
        fr = focused.BoundingRectangle
        w_top, w_h, _ = _rect_wh(wr)
        f_top, f_h, _ = _rect_wh(fr)
        top_inset = f_top - w_top
        return is_composer_focus(
            control_type=getattr(focused, "ControlTypeName", "") or "",
            name=getattr(focused, "Name", "") or "",
            top_inset=top_inset,
            control_height=f_h,
            window_height=w_h,
            browser=browser,
        )
    except Exception:
        logger.debug("判断输入框焦点失败", exc_info=True)
        return False


def _foreground_hwnd() -> int:
    if _HAS_DARWIN:
        return foreground_window_id()
    if not _HAS_WIN:
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def _paste_flow(
    text: str,
    submit: bool,
    *,
    foreground_ok,
    browser: bool,
    submit_vks: tuple[int, ...],
    focus_identity=None,
    prepare_focus=None,
    submit_action=None,
    include_image: bool = True,
    image_sequence: int | None = None,
) -> str:
    """粘贴主流程：前台判定 → 确认输入框焦点 →
    剪贴板有图先贴图 → 贴文字 → submit 时按发送键 → 尽量恢复剪贴板。
    返回 ok / not_foreground / not_composer / clipboard / unavailable。"""
    if not (_HAS_WIN or _HAS_DARWIN) or not text:
        return UNAVAILABLE

    inited = False
    try:
        import comtypes

        comtypes.CoInitialize()
        inited = True
    except Exception:
        pass
    try:
        if not foreground_ok():
            logger.info("前台不是目标应用，取消粘贴")
            return NOT_FOREGROUND
        fg = _foreground_hwnd()
        if prepare_focus is not None:
            error = prepare_focus(fg)
            if error is not None:
                return error
        identity = None
        if focus_identity is not None:
            identity = focus_identity(fg)
            focused = identity is not None
        elif browser:
            focused = _composer_focused(fg)
        else:
            focused = _composer_focused(fg, browser=False)
        if not focused:
            logger.info("焦点不在输入框，取消粘贴")
            return NOT_COMPOSER

        def focus_unchanged() -> bool:
            return _foreground_hwnd() == fg and (
                focus_identity is None or focus_identity(fg) == identity
            )

        snap = _snapshot_clipboard()
        has_image = include_image and _snapshot_has_image(snap)
        try:
            if has_image:
                if not focus_unchanged():
                    return NOT_COMPOSER
                has_image = image_sequence is None or clipboard_sequence() == image_sequence
                if has_image:
                    _send_keys(_VK_CONTROL, _VK_V)
                    logger.info("已触发剪贴板图片粘贴")
                    time.sleep(_IMAGE_SETTLE_SEC)
            if not _set_clipboard_text(text):
                logger.warning("写剪贴板失败")
                return CLIPBOARD
            time.sleep(_KEY_GAP_SEC)
            if not focus_unchanged():
                return NOT_COMPOSER
            _send_keys(_VK_CONTROL, _VK_V)
            time.sleep(_KEY_GAP_SEC)
            if submit:
                if not focus_unchanged():
                    return NOT_COMPOSER
                if submit_action is not None:
                    return submit_action(fg, identity)
                _send_keys(*submit_vks)
            logger.info(
                "已粘贴进输入框（%d 字, 图=%s, 回车=%s）",
                len(text),
                has_image,
                submit,
            )
            return OK
        finally:
            _restore_clipboard(snap)
    finally:
        if inited:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def paste_into_composer(
    text: str, port: int, submit: bool = True, *, steer_session: str | None = None,
    include_image: bool = True, image_sequence: int | None = None,
) -> str:
    """把文字（及已复制的图）粘贴进 Kimi Web 当前焦点输入框。

    返回 ok / not_foreground / not_composer / clipboard / unavailable。
    不 SetForegroundWindow，不寻找输入框。
    """
    def foreground_ok() -> bool:
        state, sid = foreground_kimi_state(port)
        return state != "away" and (steer_session is None or sid == steer_session)

    def steer(hwnd, identity) -> str:
        if not foreground_ok() or _foreground_hwnd() != hwnd or not _composer_focused(hwnd):
            return NOT_COMPOSER
        _send_keys(_VK_CONTROL, _VK_S)
        return OK

    return _paste_flow(
        text,
        submit,
        foreground_ok=foreground_ok,
        browser=True,
        submit_vks=(_VK_RETURN,),
        submit_action=steer if steer_session is not None else None,
        include_image=include_image,
        image_sequence=image_sequence,
    )


def paste_into_dsh(text: str, submit: bool, *, foreground_ok, submit_key: str = "enter") -> str:
    """把文字（及已复制的图）粘贴进 DSH 桌面版当前焦点输入框。
    前台判定由调用方（targets.dsh）给；跳过浏览器特异的 omnibox 检查。"""
    return _paste_flow(
        text,
        submit,
        foreground_ok=foreground_ok,
        browser=False,
        submit_vks=submit_key_vks(submit_key),
    )


def paste_into_desktop_composer(
    text: str, submit: bool, *, foreground_ok, focus_identity, submit_action,
    include_image: bool, prepare_focus=None, image_sequence: int | None = None,
) -> str:
    """使用目标应用提供的输入框身份检查和发送操作。"""
    return _paste_flow(
        text,
        submit,
        foreground_ok=foreground_ok,
        browser=False,
        submit_vks=(),
        focus_identity=focus_identity,
        prepare_focus=prepare_focus,
        submit_action=submit_action,
        include_image=include_image,
        image_sequence=image_sequence,
    )
