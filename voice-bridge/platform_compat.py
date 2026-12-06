"""Windows / macOS 进程与单实例兼容辅助。

SPDX-License-Identifier: Apache-2.0
Copyright 2026 MicToAgent contributors
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from envutil import project_root

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"
_LOCKS: dict[str, object] = {}


def venv_python(*, gui: bool = False) -> Path:
    root = project_root()
    if IS_WINDOWS:
        return root / ".venv" / "Scripts" / ("pythonw.exe" if gui else "python.exe")
    return root / ".venv" / "bin" / "python"


def popen_kwargs() -> dict:
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def create_mutex(name: str) -> tuple[bool, object | None]:
    if IS_WINDOWS:
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
        created = ctypes.windll.kernel32.GetLastError() != 183
        return created, handle
    import fcntl

    path = Path(tempfile.gettempdir()) / f"{name}.lock"
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False, None
    _LOCKS[name] = handle
    return True, handle


def mutex_exists(name: str) -> bool:
    if IS_WINDOWS:
        handle = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, name)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    import fcntl

    path = Path(tempfile.gettempdir()) / f"{name}.lock"
    try:
        handle = path.open("a+")
    except OSError:
        return False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def terminate_pid(pid: int) -> None:
    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            **popen_kwargs(),
        )
        return
    os.kill(pid, 15)


def assistant_pids() -> list[int]:
    own = {os.getpid(), os.getppid()}
    if IS_WINDOWS:
        ps = (
            "$procs = Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" |"
            " Where-Object { $_.CommandLine -match"
            " 'voice-core|adapter\\.py|mic-gate|panel\\.pyw' };"
            "$procs.ProcessId -join ' '"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=20,
            **popen_kwargs(),
        )
        return [
            int(value) for value in result.stdout.split()
            if value.strip().isdigit() and int(value) not in own
        ]
    result = subprocess.run(
        ["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=10,
    )
    pids = []
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) != 2 or not fields[0].isdigit():
            continue
        pid = int(fields[0])
        if pid not in own and any(
            marker in fields[1]
            for marker in ("voice-core", "adapter.py", "mic-gate", "panel.pyw")
        ):
            pids.append(pid)
    return pids
