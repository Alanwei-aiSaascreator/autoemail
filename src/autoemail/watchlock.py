# -*- coding: utf-8 -*-
"""守护单实例锁：防止手动批次与守护并发跑批导致 case_no 撞号/重复发送。

原理：用操作系统级文件锁（Windows msvcrt / POSIX fcntl）独占锁文件。
- 抢占是原子的：第二个实例拿不到锁直接失败返回，天然无竞态；
- 进程退出（含崩溃）由操作系统自动释放锁，无需人工清理。

历史教训：早期用「读 PID→判活→写 PID」实现，非原子——两个实例在同
一毫秒启动时会同时读到"无锁"再各自写入，双双通过校验形成双守护，
2026-12-01 实际发生并发跑批，撞 case_no 且重复发送询价。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 持锁进程需保持文件句柄存活（句柄关闭即释放锁），故缓存到模块级
_HELD: dict[str, int] = {}


def acquire_lock(lock_path: Path) -> bool:
    """尝试获取守护锁。成功返回 True；已有存活实例返回 False。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path)
    fd = os.open(key, os.O_CREAT | os.O_RDWR)
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    # 抢锁成功后再写 PID（信息用途，便于排查当前持锁者）
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode("ascii"))
    _HELD[key] = fd
    return True


def holds_lock(lock_path: Path) -> bool:
    """当前进程是否仍持有锁（守护每轮自检，异常情况兜底自行退出）。"""
    key = str(lock_path)
    if key not in _HELD:
        return False
    try:
        return int(lock_path.read_text(encoding="ascii").strip() or 0) == os.getpid()
    except (ValueError, OSError):
        return False


def release_lock(lock_path: Path) -> None:
    key = str(lock_path)
    fd = _HELD.pop(key, None)
    if fd is None:
        return
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass
