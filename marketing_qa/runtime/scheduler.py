"""顺序任务调度器与每日定时装饰器。

- 批次按触发时间排序，逐个顺序执行；任一任务失败即中止并抛 BatchFailedError；
- 没有状态机、注册表与查询接口：常驻互斥由 runtime.lock 承担，失败可观测由 CLI 承担。
"""

from __future__ import annotations

import asyncio
import calendar
import functools
import inspect
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class BatchFailedError(RuntimeError):
    """批次中某任务失败，携带原始异常便于上层日志记录。"""

    def __init__(self, trigger_date: str, cause: BaseException):
        super().__init__(f"批次 {trigger_date} 执行失败: {cause}")
        self.trigger_date = trigger_date
        self.cause = cause


@dataclass(frozen=True)
class ScheduledBatch:
    trigger_time: datetime
    tasks: tuple


class SequentialTaskScheduler:
    """顺序执行的任务调度器（先创建先执行，无排序/状态机）。

    实际调用方每批次只创建一批，按触发时间排序从未生效；保留批次对象仅为
    携带 trigger_date 与任务元组。
    """

    def __init__(self):
        self._batches: deque[ScheduledBatch] = deque()

    def create_batch(self, tasks, trigger_time: datetime) -> None:
        self._batches.append(ScheduledBatch(trigger_time, tuple(tasks)))
        logger.info("新的批任务已于 %s 创建", trigger_time.strftime("%Y-%m-%d %H:%M:%S"))

    async def run(self) -> None:
        """逐个批次顺序执行，失败即上抛。"""
        while self._batches:
            await self._execute_batch(self._batches.popleft())

    async def _execute_batch(self, batch: ScheduledBatch) -> None:
        trigger_date = batch.trigger_time.strftime("%Y-%m-%d")
        logger.info("开始执行批次 %s 任务", trigger_date)
        for i, (func, args, kwargs) in enumerate(batch.tasks):
            logger.info("执行 %s 任务 %d/%d: %s",
                        trigger_date, i + 1, len(batch.tasks), func.__name__)
            try:
                await func(*args, **kwargs)
                logger.info("任务完成: %s", func.__name__)
            except Exception as exc:
                logger.error("任务失败: %s，批次 %s 终止", exc, trigger_date)
                raise BatchFailedError(trigger_date, exc) from exc
        logger.info("批次 %s 执行完成：成功 %d", trigger_date, len(batch.tasks))


async def _wait_with_heartbeat(next_run: datetime, heartbeat: Callable,
                               interval: float) -> None:
    """等待期间按墙上钟分片复核，并周期性回调心跳。

    「时钟跳变 / 唤醒过早」只在**本应到点的最后一片**睡完后仍未到目标时刻时
    才告警；普通分片（step < remaining）是正常行为，不能每次心跳都打 WARNING，
    否则按 60s 心跳每天会产生上千条噪声并淹没真正的时钟异常。
    """
    while True:
        remaining = (next_run - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        step = min(remaining, interval)
        final_slice = step >= remaining
        await asyncio.sleep(step)
        try:
            await asyncio.to_thread(heartbeat)
        except Exception as exc:
            logger.warning("调度空闲心跳刷新失败（不影响调度）: %s", exc)
        if final_slice and (next_run - datetime.now()).total_seconds() > 0:
            logger.warning("时钟跳变或唤醒过早，继续等待至 %s",
                           next_run.strftime("%Y-%m-%d %H:%M:%S"))


def schedule_at(hour: int, minute: int = 0, second: int = 0,
                day_of_month: Optional[int] = None,
                heartbeat: Callable | None = None,
                heartbeat_interval: float = 0):
    """异步定时任务装饰器：每天或每月特定日唤起，异常上抛不吞没。"""

    def decorator(func: Callable):
        if not inspect.iscoroutinefunction(func):
            raise TypeError(f"{func.__name__} 必须是异步函数(async def)")

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            while True:
                now = datetime.now()
                logger.info(" ===================== %s ===================== ",
                            now.strftime("%Y-%m-%d %H:%M:%S"))
                if day_of_month is None:
                    next_run = datetime(now.year, now.month, now.day, hour, minute, second)
                    if now >= next_run:
                        next_run += timedelta(days=1)
                else:
                    def get_valid_day(year: int, month: int, target_day: int) -> int:
                        _, last_day = calendar.monthrange(year, month)
                        return min(target_day, last_day)

                    valid_day = get_valid_day(now.year, now.month, day_of_month)
                    next_run = datetime(now.year, now.month, valid_day, hour, minute, second)
                    if now >= next_run:
                        next_year = now.year + 1 if now.month == 12 else now.year
                        next_month = 1 if now.month == 12 else now.month + 1
                        next_valid_day = get_valid_day(next_year, next_month, day_of_month)
                        next_run = datetime(next_year, next_month, next_valid_day,
                                            hour, minute, second)

                wait_seconds = (next_run - now).total_seconds()
                if wait_seconds > 0:
                    if heartbeat is not None and heartbeat_interval > 0:
                        await _wait_with_heartbeat(next_run, heartbeat, heartbeat_interval)
                    else:
                        await asyncio.sleep(wait_seconds)
                        while True:
                            remaining = (next_run - datetime.now()).total_seconds()
                            if remaining <= 0:
                                break
                            logger.warning("时钟跳变或唤醒过早，继续等待 %.0f 秒至 %s",
                                           remaining,
                                           next_run.strftime("%Y-%m-%d %H:%M:%S"))
                            await asyncio.sleep(remaining)

                late_seconds = (datetime.now() - next_run).total_seconds()
                if late_seconds > 60:
                    logger.warning("唤醒晚于调度时刻 %.0f 秒，仍执行本次唤起", late_seconds)

                try:
                    await func(*args, **kwargs)
                except Exception as exc:
                    logger.exception("定时任务执行失败: %s", exc)
                    raise

        return wrapper

    return decorator
