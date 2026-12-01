# -*- coding: utf-8 -*-
"""守护单实例锁：防止手动批次与守护并发跑批导致 case_no 撞号/重复发送。

原理：锁文件写入当前持锁进程 PID，启动时检测——
- 无锁文件或持锁进程已死 → 抢锁接管；
- 持锁进程存活 → 拒绝启动（退出码 3），避免双实例。
锁文件随进程存活由 PID 校验兜底，进程崩溃后下次启动自动接管。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def acquire_lock(lock_path: Path) -> bool:
    """尝试获取守护锁。成功返回 True；已有存活实例返回 False。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()

    if lock_path.exists():
        try:
            old_pid = int(lock_path.read_text(encoding="ascii").strip() or 0)
        except (ValueError, OSError):
            old_pid = 0
        if old_pid and old_pid != pid and _pid_alive(old_pid):
            return False

    lock_path.write_text(str(pid), encoding="ascii")
    return True


def release_lock(lock_path: Path) -> None:
    try:
        if lock_path.exists():
            lock_path.unlink()
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    # POSIX：发信号 0 探活
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
