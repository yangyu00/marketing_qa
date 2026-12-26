"""批次执行统一口径：``--once`` 与常驻共用同一条链路。

锁 → 取消事件 / 批次预算 / 取数截止时间 → 心跳与状态 → 顺序调度 →
会话关闭 → 收尾清理 → 释放锁，全部在此定义一次。调用方只用 ``strict``、
``spec`` 与 ``status_owner`` 表达差异：

* 常驻：``strict=False``（锁冲突跳过本次唤起）、``status_owner=resident``；
* 补跑：``strict=True``（锁冲突拒绝执行）、``spec`` 可裁剪步骤、
  ``status_owner=once``（独立状态分片，收尾时移除）。

单线收敛：进程内只有一把调度锁、一个模型配额对象；状态分片只按执行者区分。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timedelta

from marketing_qa.clients.model_client import make_model_api
from marketing_qa.pipeline.fetch import sftp_get
from marketing_qa.pipeline.generate import generate_qa
from marketing_qa.pipeline.retry import retry_on_error
from marketing_qa.pipeline.upload import sftp_put

from . import lock as file_lock
from . import model_quota
from . import status as batch_status
from .budget import batch_budget, effective_fetch_retries, fetch_budget
from .retention import TMP_MAX_AGE_SECONDS, cleanup
from .scheduler import SequentialTaskScheduler

logger = logging.getLogger(__name__)

SCHEDULE_LOCK = asyncio.Lock()


async def acquire_batch_lock(settings, *, strict: bool,
                             status_owner: str = batch_status.STATUS_OWNER_RESIDENT):
    """批次锁唯一入口：补跑冲突时上抛，常驻调度冲突时跳过本次唤起。"""
    fd = await asyncio.to_thread(file_lock.acquire, settings.lock_path())
    if fd is None:
        message = "另一实例持有批次锁，避免并发写同一份产物"
        if strict:
            # 冲突发生在 execute_batch 的 try 之前，不会走收尾 remove_status；
            # 写一次 once 分片让 ./run.sh alert 能看到拒绝原因，由孤儿分片规则回收。
            if status_owner == batch_status.STATUS_OWNER_ONCE:
                batch_status.record_result(settings, "failure",
                                           f"{message}，补跑拒绝执行",
                                           owner=status_owner)
            raise file_lock.BatchLockError(f"{message}，补跑拒绝执行")
        logger.error("[%s] %s，跳过本次调度", settings.profile, message)
        batch_status.record_result(settings, "failure", f"{message}，跳过本次调度")
        return None
    if fd is file_lock.UNSUPPORTED:
        logger.warning("[%s] 当前平台无跨进程锁，仅在进程内互斥", settings.profile)
    return fd


async def run_scheduler(scheduler: SequentialTaskScheduler, config: dict) -> None:
    """统一批次级模型会话的生命周期：生成与重分析阶段复用同一连接池。

    wait_for 超时会取消本协程，finally 里的 await 若被二次取消会留下未关闭的
    aiohttp 会话；shield 让 aclose 在独立任务里跑完，常驻进程不再累积连接泄漏。
    """
    client = config.get("MODEL_CLIENT")
    try:
        await scheduler.run()
    finally:
        if client is not None:
            try:
                await asyncio.shield(client.aclose())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("批次级模型会话关闭失败（不影响批次结果）: %s", exc)


def task_pipeline(settings, trigger_time: datetime,
                  cancel_event: threading.Event | None = None,
                  fetch_deadline: datetime | None = None):
    """构造四步流水线；注入取消事件、取数截止时间与生效轮询次数。"""
    cfg = settings.transport_config(trigger_time)
    # 生效轮询次数在此唯一注入：RETRY_TIMES 只保留生效值，名义值另命名供排障对照。
    max_seconds = batch_budget(settings)
    cfg["RETRY_TIMES"] = effective_fetch_retries(settings, max_seconds)
    cfg["NOMINAL_RETRY_TIMES"] = settings.retry_times
    # 并发上限由 cfg["MODEL_CONCURRENCY"] 单源提供，与配额对象的 limit 同源，
    # 不再额外传一份 concurrency 参数，避免 transport_config 投影漏键时隐性 KeyError。
    cfg["MODEL_CLIENT"] = make_model_api(cfg, model_quota.quota())
    if cancel_event is not None:
        cfg["CANCEL_EVENT"] = cancel_event
    if fetch_deadline is not None:
        cfg["FETCH_DEADLINE"] = fetch_deadline
    tasks = [
        (sftp_get, (cfg,), {}),
        (generate_qa, (cfg,), {}),
        (retry_on_error, (cfg,), {}),
        (sftp_put, (cfg,), {}),
    ]
    return tasks, cfg


async def _heartbeat_loop(settings, cancel_event: threading.Event,
                          interval_seconds: float, *,
                          owner: str = batch_status.STATUS_OWNER_RESIDENT) -> None:
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            if cancel_event.is_set():
                return
            await asyncio.to_thread(batch_status.record_heartbeat, settings, owner)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[%s] 心跳刷新失败（不影响批次）: %s", settings.profile, exc)


async def execute_batch(settings, trigger_time: datetime, *, spec: int = 0,
                        strict: bool = True,
                        status_owner: str = batch_status.STATUS_OWNER_RESIDENT,
                        observe: bool = True,
                        cleanup_after: bool = True) -> None:
    """执行一次批次的唯一入口；异常上抛，状态与收尾在 finally 中保证。"""
    if not strict and SCHEDULE_LOCK.locked():
        logger.error("[%s] 上一批次尚未结束，跳过本次调度（避免批次重叠与重复回传）",
                     settings.profile)
        batch_status.record_result(settings, "failure",
                                   "上一批次尚未结束，跳过本次调度",
                                   owner=status_owner)
        return

    async with SCHEDULE_LOCK:
        fd = await acquire_batch_lock(settings, strict=strict,
                                      status_owner=status_owner)
        if fd is None:
            return
        cancel_event = threading.Event()
        heartbeat_task: asyncio.Task | None = None
        timed_out = False
        cancelled = False
        try:
            if observe:
                batch_status.record_start(settings, owner=status_owner)
                heartbeat_task = asyncio.create_task(_heartbeat_loop(
                    settings, cancel_event, settings.status_heartbeat_seconds,
                    owner=status_owner))
            max_seconds = batch_budget(settings)
            fetch_deadline = datetime.now() + timedelta(
                seconds=fetch_budget(settings, max_seconds))
            scheduler = SequentialTaskScheduler()
            tasks, cfg = task_pipeline(settings, trigger_time, cancel_event,
                                       fetch_deadline)
            if spec:
                tasks = [tasks[spec - 1]]
            scheduler.create_batch(tasks=tasks, trigger_time=trigger_time)
            try:
                await asyncio.wait_for(run_scheduler(scheduler, cfg),
                                       timeout=max_seconds)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                timed_out = True
                if observe:
                    batch_status.record_result(
                        settings, "failure", f"批次超期: {exc}", owner=status_owner)
                raise
            except asyncio.CancelledError:
                cancelled = True
                # 进程收到 SIGTERM/SIGINT 或外层取消：状态分片不能停在 phase=running
                if observe:
                    batch_status.record_result(
                        settings, "failure", "批次被取消（进程终止或外层取消）",
                        owner=status_owner)
                raise
            except Exception as exc:
                if observe:
                    batch_status.record_result(settings, "failure", exc,
                                               owner=status_owner)
                raise
            else:
                if observe:
                    batch_status.record_result(settings, "success",
                                               owner=status_owner)
        finally:
            # 先置位取消：wait_for 超时/外层取消后残留的同步 IO 与回传落正式名都据此中止
            cancel_event.set()
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            if cleanup_after:
                try:
                    await asyncio.to_thread(
                        cleanup, settings,
                        tmp_max_age_seconds=TMP_MAX_AGE_SECONDS,
                        tmp_scope="profile",
                    )
                except Exception as exc:
                    logger.warning("[%s] 批次收尾清理失败: %s", settings.profile, exc)
            if (timed_out or cancelled) and settings.cancel_grace_seconds:
                try:
                    await asyncio.sleep(settings.cancel_grace_seconds)
                except asyncio.CancelledError:
                    pass
            if observe and status_owner != batch_status.STATUS_OWNER_RESIDENT:
                batch_status.remove_status(settings, owner=status_owner)
            await asyncio.to_thread(file_lock.release, fd)
