"""检测游戏进程是否正在运行。

只依赖 Windows 自带的 API（kernel32 / psapi），不引入 psutil 等第三方库。
命中规则（满足任意一条即视为游戏正在运行）：

1. 进程名属于 :data:`GAME_EXE_NAMES`（启动器 / 主程序）；
2. 进程的可执行文件位于游戏根目录（``res`` 目录的上一级）之下。

替换 ``obj_char.package`` 时如果游戏正在读取这些文件，可能导致文件被占用、
客户端资源校验失败或闪退，所以写操作前应调用 :func:`find_game_processes`。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from pathlib import Path

# 九阴真经客户端常见的进程名；不同版本可能不同，必要时在这里补充。
GAME_EXE_NAMES = frozenset({"fxgame.exe", "fxlaunch.exe"})

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_PID_COUNT = 8192
_MAX_IMAGE_PATH = 32768


def find_game_processes(game_root: str | Path | None = None) -> list[str]:
    """返回正在运行的游戏进程描述（例如 ``fxgame.exe（PID 1234）``）。

    ``game_root`` 传入 ``res`` 目录的上一级；为 ``None`` 时只按进程名判断。
    非 Windows 平台返回空列表。无法读取路径的进程会被跳过（通常是系统进程）。
    """
    if os.name != "nt":
        return []

    try:
        root = Path(game_root).resolve() if game_root else None
    except (OSError, ValueError):
        root = None
    root_norm = None
    root_prefix = None
    if root is not None:
        root_norm = os.path.normcase(os.path.abspath(str(root)))
        root_prefix = root_norm.rstrip("\\/") + os.sep

    current_pid = os.getpid()
    hits: list[str] = []
    seen: set[tuple[str, int]] = set()

    for pid, image in _iter_process_images():
        if pid == current_pid:
            continue
        name = Path(image).name
        matched = name.lower() in GAME_EXE_NAMES
        if not matched and root_prefix is not None:
            # 只用字符串前缀比较；原来对每个进程做 Path.resolve() 会频繁访问磁盘。
            image_norm = os.path.normcase(image)
            matched = (image_norm == root_norm
                       or image_norm.startswith(root_prefix))
        key = (name.lower(), pid)
        if matched and key not in seen:
            seen.add(key)
            hits.append(f"{name}（PID {pid}）")

    hits.sort()
    return hits


def _iter_process_images():
    """遍历 (pid, exe 完整路径)；无权限读取的进程直接跳过。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    enum_processes = _enum_processes_fn(kernel32)
    if enum_processes is None:
        return

    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE

    query_image = kernel32.QueryFullProcessImageNameW
    query_image.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query_image.restype = wintypes.BOOL

    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    pids = (wintypes.DWORD * _MAX_PID_COUNT)()
    needed = wintypes.DWORD()
    if not enum_processes(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return
    count = min(needed.value // ctypes.sizeof(wintypes.DWORD), _MAX_PID_COUNT)

    buffer = ctypes.create_unicode_buffer(_MAX_IMAGE_PATH)
    for i in range(count):
        pid = int(pids[i])
        if not pid:
            continue
        handle = open_process(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            continue
        try:
            size = wintypes.DWORD(_MAX_IMAGE_PATH)
            if query_image(handle, 0, buffer, ctypes.byref(size)):
                yield pid, buffer.value
        finally:
            close_handle(handle)


def _enum_processes_fn(kernel32):
    """优先使用 kernel32.K32EnumProcesses，旧系统回退到 psapi.EnumProcesses。"""
    fn = getattr(kernel32, "K32EnumProcesses", None)
    if fn is None:
        try:
            fn = ctypes.WinDLL("psapi", use_last_error=True).EnumProcesses
        except OSError:
            return None
    fn.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                   ctypes.POINTER(wintypes.DWORD)]
    fn.restype = wintypes.BOOL
    return fn
