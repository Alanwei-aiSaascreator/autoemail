# -*- coding: utf-8 -*-
"""守护单实例锁：验证第二个持有者必然失败（防双守护并发跑批）。"""

import subprocess
import sys
import time
from pathlib import Path

from autoemail.watchlock import acquire_lock, release_lock

_HOLD = (
    "import sys, time\n"
    "from pathlib import Path\n"
    "from autoemail.watchlock import acquire_lock\n"
    "print(acquire_lock(Path(sys.argv[1])))\n"
    "sys.stdout.flush()\n"
    "time.sleep(5)\n"
)


def test_second_instance_cannot_hold_lock(tmp_path: Path) -> None:
    lock = tmp_path / "watch.lock"
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(lock)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "True"  # 子进程先拿到锁
        # 同一把锁，主进程此刻必须抢不到
        assert acquire_lock(lock) is False
    finally:
        child.terminate()
        child.wait(timeout=10)


def test_release_allows_reacquire(tmp_path: Path) -> None:
    lock = tmp_path / "watch.lock"
    assert acquire_lock(lock) is True
    assert acquire_lock(lock) is False  # 已持有，仍拿不到（同一进程句柄冲突）
    release_lock(lock)
    assert acquire_lock(lock) is True  # 释放后可重新获取
    release_lock(lock)
