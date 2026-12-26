"""跨进程批次互斥：fcntl 文件锁，补上进程内 asyncio.Lock 覆盖不到的场景。

``acquire`` 三态：返回 fd（>0）拿到排他锁；返回 ``None`` 表示另一实例持锁；
返回 ``UNSUPPORTED`` 表示平台没有 fcntl，退化为仅在进程内互斥。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    import fcntl
except ImportError:
    fcntl = None

UNSUPPORTED = object()


class BatchLockError(RuntimeError):
    """补跑时另一实例持有批次锁，拒绝并发执行。"""


def acquire(path: Path):
    """非阻塞获取排他锁；拿不到返回 None，无 fcntl 返回 UNSUPPORTED。"""
    if fcntl is None:
        logger.warning("当前平台不支持 fcntl，跨进程批次锁退化为无锁（仅进程内互斥）")
        return UNSUPPORTED
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def release(fd) -> None:
    if fd is None or fd is UNSUPPORTED:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
