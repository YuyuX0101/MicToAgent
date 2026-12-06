"""桌面系统通知（Windows / macOS）。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

import os
import subprocess
import sys

_toaster = None


def system_notify(text: str) -> None:
    if os.name == "nt":
        global _toaster
        if _toaster is None:
            from windows_toasts import WindowsToaster

            _toaster = WindowsToaster("MicToAgent")
        from windows_toasts import Toast

        _toaster.show_toast(Toast([text]))
        return
    if sys.platform == "darwin":
        safe = " ".join(str(text).split()).replace("\\", "\\\\").replace('"', '\\"')
        subprocess.Popen(
            ["osascript", "-e", f'display notification "{safe}" with title "MicToAgent"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
