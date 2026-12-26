"""按业务线的模型并发总闸：用 N 个 token 文件 + ``fcntl.flock`` 实现可跨容器共享的配额。

一次模型请求必须先非阻塞拿到一个 token，拿不到就异步递增退避重试，释放时解锁。
token 文件位于挂卷内的 ``output/``，常驻与补跑容器看到同一份目录。
每条业务线持有独立的一组 token（文件名带业务线名），互不均占额度；同一业务线的
常驻与补跑容器共享同一组 token。无 fcntl 的平台回落到 ``asyncio.Semaphore``
（退化为进程内限流）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

logger = logging.getLogger(__name__)

TOKEN_PREFIX = ".model_quota."
TOKEN_SUFFIX = ".token"
POLL_INTERVAL_SECONDS = 0.05
_LEASE: ContextVar = ContextVar("marketing_qa_model_quota_lease", default=None)
# 批次入口按业务线构造一次，整条执行链路（常驻 / 补跑）共享这张表
MODEL_QUOTAS: ContextVar = ContextVar("marketing_qa_model_quotas", default={})


class ModelQuotaTimeoutError(asyncio.TimeoutError):
    """等待跨进程配额 token 超过上限；继承 TimeoutError，沿用客户端超时分支。"""


def set_quotas(quotas: dict) -> None:
    """登记本进程各业务线的配额对象（按线独立）。"""
    MODEL_QUOTAS.set(dict(quotas))


def quota_for(profile: str):
    """取某条业务线的请求级配额；未登记时回落客户端自带的进程内信号量。"""
    return MODEL_QUOTAS.get().get(profile)


@dataclass(frozen=True)
class _Lease:
    fd: int | None


class CrossProcessQuota:
    """与 asyncio.Semaphore 同形状的 async context manager。"""

    def __init__(self, directory: Path, limit: int, name: str = "",
                 poll_interval: float = POLL_INTERVAL_SECONDS,
                 acquire_timeout: float | None = None):
        self._directory = Path(directory)
        self._limit = max(1, int(limit))
        self._value = self._limit
        self._name = (name or "").strip()
        self._poll_interval = poll_interval
        self._acquire_timeout = acquire_timeout

    def _token_path(self, index: int) -> Path:
        stem = f"{self._name}." if self._name else ""
        return self._directory / f"{TOKEN_PREFIX}{stem}{index}{TOKEN_SUFFIX}"

    def _try_acquire(self) -> _Lease | None:
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("模型配额目录不可用，本次请求不限流: %s", exc)
            return _Lease(None)
        for index in range(self._limit):
            path = self._token_path(index)
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
            except OSError as exc:
                logger.warning("模型配额 token 打开失败（跳过该 token）: %s", exc)
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return _Lease(fd)
            except BlockingIOError:
                os.close(fd)
            except OSError as exc:
                os.close(fd)
                logger.warning("模型配额 token 获取异常: %s", exc)
        return None

    async def acquire(self) -> _Lease:
        """获取请求级配额；acquire_timeout 到点抛明确异常，不再无限等待。"""
        loop = asyncio.get_running_loop()
        deadline = (loop.time() + self._acquire_timeout
                    if self._acquire_timeout else None)
        delay = self._poll_interval
        while True:
            lease = await asyncio.to_thread(self._try_acquire)
            if lease is not None:
                return lease
            if deadline is not None and loop.time() >= deadline:
                message = (f"[{self._name or 'default'}] 等待模型配额 token 超时 "
                           f"{self._acquire_timeout}s，limit={self._limit}")
                logger.error("%s", message)
                raise ModelQuotaTimeoutError(message)
            await asyncio.sleep(delay)
            delay = min(delay * 2, POLL_INTERVAL_SECONDS * 4)

    def release(self, lease: _Lease | None) -> None:
        if lease is None or lease.fd is None:
            return
        try:
            fcntl.flock(lease.fd, fcntl.LOCK_UN)
        finally:
            os.close(lease.fd)

    async def __aenter__(self):
        lease = await self.acquire()
        _LEASE.set(lease)
        return self

    async def __aexit__(self, *exc_info) -> None:
        self.release(_LEASE.get())
        _LEASE.set(None)


def build(directory: Path, limit: int, name: str = "",
          acquire_timeout: float | None = None):
    """按平台能力构造某条业务线的配额；无 fcntl 时回落到进程内信号量。"""
    if fcntl is None:
        logger.warning("当前平台不支持 fcntl，模型并发总闸退化为进程内信号量")
        return asyncio.Semaphore(max(1, int(limit)))
    return CrossProcessQuota(directory, limit, name=name,
                             acquire_timeout=acquire_timeout)
