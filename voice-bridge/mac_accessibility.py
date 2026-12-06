"""macOS Accessibility（AXUIElement）窗口与控件辅助。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from AppKit import NSWorkspace
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
)


@dataclass(frozen=True)
class AXNode:
    element: Any
    role: str
    name: str
    value: str
    enabled: bool
    offscreen: bool
    frame: tuple[float, float, float, float]
    parent: Any = None


def _attribute(element, name: str, default=None):
    error, value = AXUIElementCopyAttributeValue(element, name, None)
    return default if error else value


def _frame(_element) -> tuple[float, float, float, float]:
    # PyObjC 尚不支持 AXValueGetValue；焦点与队列操作不依赖坐标。
    return 0.0, 0.0, 0.0, 0.0


def _node(element, parent=None) -> AXNode:
    role = str(_attribute(element, "AXRole", "") or "")
    names = [
        _attribute(element, "AXTitle"),
        _attribute(element, "AXDescription"),
        _attribute(element, "AXRoleDescription"),
        _attribute(element, "AXHelp"),
    ]
    name = next((str(value) for value in names if value), "")
    value = _attribute(element, "AXValue")
    return AXNode(
        element=element,
        role=role,
        name=name,
        value="" if value is None else str(value),
        enabled=bool(_attribute(element, "AXEnabled", True)),
        offscreen=bool(_attribute(element, "AXOffscreen", False)),
        frame=_frame(element),
        parent=parent,
    )


def _children(element) -> list:
    value = _attribute(element, "AXChildren", [])
    return list(value) if value is not None else []


def walk(root, *, max_depth: int = 64, max_nodes: int = 4000):
    count = 0

    def visit(element, depth, parent):
        nonlocal count
        if depth > max_depth or count >= max_nodes:
            return
        node = _node(element, parent)
        count += 1
        yield node
        for child in _children(element):
            yield from visit(child, depth + 1, node)

    yield from visit(root, 0, None)


def front_application():
    app = NSWorkspace.sharedWorkspace.frontmostApplication
    if app is None:
        return None
    return AXUIElementCreateApplication(app.processIdentifier)


def focused_composer(*, browser: bool) -> bool:
    app = front_application()
    if app is None:
        return False
    focused = _attribute(app, "AXFocusedUIElement")
    if focused is None:
        return False
    node = _node(focused)
    role_type = {
        "AXTextArea": "EditControl",
        "AXTextField": "EditControl",
        "AXComboBox": "ComboBoxControl",
    }.get(node.role, node.role)
    if role_type not in {"EditControl", "ComboBoxControl"}:
        return False
    from draft_input import is_composer_focus

    return is_composer_focus(
        control_type=role_type,
        name=node.name,
        top_inset=200,
        control_height=80,
        window_height=800,
        browser=browser,
    )


def find_composer(labels: set[str]):
    app = front_application()
    if app is None:
        return None
    normalized = {label.casefold() for label in labels}
    matches = [
        node for node in walk(app)
        if node.role in {"AXTextArea", "AXTextField"}
        and node.enabled and not node.offscreen and node.name.strip().casefold() in normalized
    ]
    return matches[0] if len(matches) == 1 else None


def focused_composer_element(labels: set[str]):
    app = front_application()
    if app is None:
        return None
    focused = _attribute(app, "AXFocusedUIElement")
    if focused is None:
        return None
    node = _node(focused)
    if node.role not in {"AXTextArea", "AXTextField"}:
        return None
    return node if node.name.strip().casefold() in {label.casefold() for label in labels} else None


def composer_submit(composer: AXNode, send_labels: set[str], queue_labels: set[str]):
    control = composer
    for _ in range(4):
        buttons = [
            node for node in walk(control.element, max_depth=4)
            if node.role == "AXButton" and node.enabled
            and node.name.strip().casefold() in send_labels | queue_labels
        ]
        if buttons:
            return buttons[0] if len(buttons) == 1 else None
        control = control.parent
        if control is None:
            break
    return None


def focus_element(node: AXNode) -> bool:
    return AXUIElementSetAttributeValue(node.element, "AXFocused", True) == 0


def queued_action(position: int, text: str):
    app = front_application()
    if app is None:
        return None
    normalized = " ".join(text.split())
    marker = f"{position}: "
    groups = []
    for node in walk(app):
        if node.role != "AXGroup" or node.offscreen or marker not in node.name:
            continue
        preview = node.name.rsplit(marker, 1)[1]
        truncated = preview.endswith("…")
        if truncated:
            preview = preview[:-1]
        if preview and (normalized == preview or truncated and normalized.startswith(preview)):
            groups.append(node)
    if len(groups) != 1:
        return None
    control = groups[0]
    for _ in range(6):
        buttons = [
            node for node in walk(control.element, max_depth=8)
            if node.role == "AXButton" and node.enabled and not node.offscreen
            and node.name.casefold() in {"steer", "插话", "引导"}
        ]
        if buttons:
            return buttons[0] if len(buttons) == 1 else None
        control = control.parent
        if control is None:
            break
    return None


def press(node: AXNode) -> bool:
    return AXUIElementPerformAction(node.element, "AXPress") == 0
