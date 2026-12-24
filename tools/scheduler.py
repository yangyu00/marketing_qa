import asyncio
import calendar
import heapq
from datetime import datetime, timedelta
from typing import List, Callable, Any, Coroutine, Optional, Union
from dataclasses import dataclass, field
from enum import Enum
import traceback
import inspect
import functools


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class SequentialTask:
    """顺序任务包装类"""
    func: Callable[..., Coroutine]
    args: tuple
    kwargs: dict
    priority: int = 0
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    exception: Exception = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None


@dataclass(order=True)
class ScheduledBatch:
    """批任务调度单元"""
    trigger_time: datetime
    tasks: List[SequentialTask] = field(compare=False)
    current_task_index: int = field(default=0, compare=False)
    is_running: bool = field(default=False, compare=False)


class SequentialTaskScheduler:
    """顺序执行的任务调度器"""

    def __init__(self):
        self._scheduled_batches = []  # 最小堆，按触发时间排序
        self._running_batches = {}  # trigger_date -> ScheduledBatch

    def create_batch(
            self,
            tasks: List[tuple[Callable[..., Coroutine], tuple, dict]],
            trigger_time: datetime
    ) -> None:
        """创建一个顺序执行的批量任务

        Args:
            tasks: 任务列表，每个元素为 (func, args, kwargs)
            trigger_time: 触发时间
        """
        sequential_tasks = []
        for priority, (func, args, kwargs) in enumerate(tasks):
            task = SequentialTask(
                func=func,
                args=args,
                kwargs=kwargs,
                priority=priority
            )
            sequential_tasks.append(task)

        batch = ScheduledBatch(
            trigger_time=trigger_time,
            tasks=sequential_tasks,
        )

        heapq.heappush(self._scheduled_batches, batch)
        print(f"新的批任务已于 {trigger_time.strftime('%Y-%m-%d %H:%M:%S')} 创建")

    async def _execute_batch(self, batch: ScheduledBatch):
        """按顺序执行批次中的所有任务"""
        batch.is_running = True
        trigger_date = batch.trigger_time.strftime("%Y-%m-%d")
        self._running_batches[trigger_date] = batch

        print(f"\n{'=' * 50}")
        print(f"开始执行批次 {trigger_date} 任务")
        print(f"{'=' * 50}")

        try:
            for i, task in enumerate(batch.tasks):
                task.start_time = datetime.now()
                task.status = TaskStatus.RUNNING

                print(f"执行 {trigger_date} 任务 {i + 1}/{len(batch.tasks)}")
                print(f"函数: {task.func.__name__}")
                print(f"开始时间: {task.start_time.strftime('%Y-%m-%d %H:%M:%S')}")

                try:
                    result = await task.func(*task.args, **task.kwargs)
                    task.result = result
                    task.status = TaskStatus.COMPLETED
                    print(f" 任务完成")
                    print(f" 结果: {result}")

                except Exception as e:
                    task.status = TaskStatus.FAILED
                    task.exception = e
                    print(f"任务失败: {e}")
                    print(f"{trigger_date} 任务因失败而停止")
                    break

                finally:
                    task.end_time = datetime.now()
                    if task.start_time and task.end_time:
                        duration = (task.end_time - task.start_time).total_seconds()
                        print(f"{trigger_date}任务 耗时: {duration:.3f}秒")

                # 任务间可以添加延迟
                if i < len(batch.tasks) - 1:
                    await asyncio.sleep(0.1)  # 任务间延迟
                    pass

        finally:
            batch.is_running = False
            self._running_batches.pop(trigger_date, None)

            # 统计批次结果
            completed = sum(1 for t in batch.tasks if t.status == TaskStatus.COMPLETED)
            failed = sum(1 for t in batch.tasks if t.status == TaskStatus.FAILED)
            cancelled = sum(1 for t in batch.tasks if t.status == TaskStatus.PENDING)

            print(f"\n{'=' * 50}")
            print(f"{trigger_date}任务 执行完成")
            print(f"  成功: {completed}, 失败: {failed}, 未执行: {cancelled}")
            print(f"{'=' * 50}\n")

    async def start_async(self):
        """启动调度器"""
        while self._scheduled_batches:
            batch = heapq.heappop(self._scheduled_batches)
            _ = asyncio.create_task(self._execute_batch(batch))

    async def start_sync(self):
        """启动调度器"""
        while self._scheduled_batches:
            batch = heapq.heappop(self._scheduled_batches)
            await asyncio.create_task(self._execute_batch(batch))

    def _find_batch(self, trigger_date: str) -> Optional[ScheduledBatch]:
        """查找批次"""
        for batch in self._scheduled_batches:
            if batch.trigger_time.strftime("%Y-%m-%d") == trigger_date:
                return batch
        return self._running_batches.get(trigger_date)

    def get_batch_status(self, trigger_date: str) -> dict:
        """获取批次状态"""
        batch = self._find_batch(trigger_date)
        if not batch:
            return {"status": "not_found"}

        tasks_status = []
        for task in batch.tasks:
            tasks_status.append({
                "function": task.func.__name__,
                "status": task.status.value,
                "result": task.result,
                "error": str(task.exception) if task.exception else None,
                "start_time": task.start_time.isoformat() if task.start_time else None,
                "end_time": task.end_time.isoformat() if task.end_time else None
            })

        return {
            "trigger_time": batch.trigger_time.isoformat(),
            "is_running": batch.is_running,
            "current_index": batch.current_task_index if batch.is_running else None,
            "total_tasks": len(batch.tasks),
            "tasks": tasks_status
        }


def schedule_at(
        hour: int,
        minute: int = 0,
        second: int = 0,
        day_of_month: Optional[int] = None
):
    """
    异步定时任务装饰器

    参数:
        hour: 小时 (0-23)
        minute: 分钟 (0-59)
        second: 秒 (0-59)
        day_of_month:
            - None: 每天运行
            - 1-31: 每月特定日期运行（会自动处理短月份，如2月31日会调整到2月最后一天）
    """

    def decorator(func: Callable):
        # 检查函数是否是协程函数
        if not inspect.iscoroutinefunction(func):
            raise TypeError(f"{func.__name__} 必须是异步函数(async def)")

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            while True:
                now = datetime.now()
                print(f" ===================== {now.strftime('%Y-%m-%d %H:%M:%S')} ===================== ")

                # 计算下次运行时间
                if day_of_month is None:
                    # 每天运行模式
                    next_run = datetime(
                        now.year, now.month, now.day,
                        hour, minute, second
                    )

                    # 如果今天的时间已过，就安排到明天
                    if now >= next_run:
                        next_run += timedelta(days=1)
                else:
                    # 每月运行模式
                    def get_valid_day(year: int, month: int, target_day: int) -> int:
                        """获取指定月份的有效天数"""
                        # 获取该月的实际天数
                        _, last_day = calendar.monthrange(year, month)
                        # 如果目标日期大于该月最后一天，则使用最后一天
                        return min(target_day, last_day)

                    # 获取当前月的有效目标日期
                    valid_day = get_valid_day(now.year, now.month, day_of_month)

                    # 尝试创建这个月的运行时间
                    next_run = datetime(
                        now.year, now.month, valid_day,
                        hour, minute, second
                    )

                    # 如果这个月的时间已过，就安排到下个月
                    if now >= next_run:
                        # 计算下个月
                        if now.month == 12:
                            next_year = now.year + 1
                            next_month = 1
                        else:
                            next_year = now.year
                            next_month = now.month + 1

                        # 获取下个月的有效目标日期
                        next_valid_day = get_valid_day(next_year, next_month, day_of_month)

                        # 创建下个月的运行时间
                        next_run = datetime(
                            next_year, next_month, next_valid_day,
                            hour, minute, second
                        )

                # 计算需要等待的秒数
                wait_seconds = (next_run - now).total_seconds()

                # 等待到指定时间
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)

                # 执行任务
                try:
                    await func(*args, **kwargs)
                except Exception as e:
                    print(f"任务执行失败: {e}")
                    # 失败后等待10分钟再重试
                    await asyncio.sleep(600)

        return wrapper

    return decorator

