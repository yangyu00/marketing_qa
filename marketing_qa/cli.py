"""统一 CLI：配置加载 → 校验 → 调度 / 单次执行 / 清理 / 自检。

启动顺序固定为 configure_logging → apply_env_file → resolve_profiles →
逐业务线 Settings.from_env(profile=...) → validate；配置实例由 run() 显式下传，
无进程内全局单例。常驻启动同时调度全部启用业务线（当前只有 marketing 一条，
注册表机制保持可扩展），每条线由 ``_supervise_profile`` 单独监督。

退出码：0 成功；2 配置/连接错误（沿 BatchFailedError.cause / __cause__ 链识别
被包装的根因）；3 运行/启动失败（带完整异常日志）。常驻模式的批次异常被监督
循环捕获后不退出进程，结果由 runtime/status.py 写入 .batch.<线>.status。
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import logging
import sys
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path

from .clients.sftp_client import SftpConnectionError
from .config.env import apply_env_file
from .config.settings import ConfigurationError, Settings, resolve_profiles
from .runtime import lock as file_lock
from .runtime import model_quota
from .runtime import status as batch_status
from .runtime.budget import (batch_budget, compute_batch_budget,
                             compute_upload_reserve, fetch_budget)
from .runtime.logging_conf import configure_logging
from .runtime.retention import TMP_MAX_AGE_SECONDS, cleanup, cleanup_many
from .runtime.scheduler import SequentialTaskScheduler, schedule_at

logger = logging.getLogger(__name__)

SUPERVISOR_BACKOFF_SECONDS = 1
SUPERVISOR_MAX_BACKOFF_SECONDS = 60
SUPERVISOR_RESET_SECONDS = 3600
CATCH_UP_MAX_LATE_SECONDS = 3 * 24 * 3600

_CATCH_UP_ATTEMPTED: set[str] = set()
_SCHEDULE_LOCKS: dict[str, asyncio.Lock] = {}
_MODEL_SEMAPHORE: ContextVar = ContextVar("marketing_qa_global_model_semaphore", default=None)


def global_model_concurrency(settings_map: dict[str, Settings]) -> int:
    return max((s.model_concurrency for s in settings_map.values()), default=1)


def _lock_for(profile: str) -> asyncio.Lock:
    return _SCHEDULE_LOCKS.setdefault(profile, asyncio.Lock())


async def _acquire_batch_lock(settings: Settings, *, strict: bool):
    """批次锁唯一入口：补跑冲突时上抛，常驻调度冲突时跳过本次唤起。"""
    fd = await asyncio.to_thread(file_lock.acquire, settings.lock_path())
    if fd is None:
        message = "另一实例持有批次锁，避免并发写同一份产物"
        if strict:
            raise file_lock.BatchLockError(f"{message}，补跑拒绝执行")
        logger.error("[%s] %s，跳过本次调度", settings.profile, message)
        batch_status.record_result(settings, "failure", f"{message}，跳过本次调度")
        return None
    if fd is file_lock.UNSUPPORTED:
        logger.warning("[%s] 当前平台无跨进程锁，仅在进程内互斥", settings.profile)
    return fd


async def _run_scheduler(scheduler: SequentialTaskScheduler, config: dict) -> None:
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


def parse_args(argv: list | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="营销策略质检批处理服务")
    parser.add_argument(
        "--once", metavar="DATE",
        help="立即跑一次；DATE 支持 YYYY-MM-DD / YYYYMMDD / YYYYMMDD000000",
    )
    parser.add_argument(
        "--spec", type=int, default=0,
        help="只执行流水线某一步：1=sftp_get, 2=generate_qa, 3=retry_on_error, "
             "4=sftp_put，从 1 开始",
    )
    parser.add_argument("--cleanup-only", action="store_true", help="只做一次保留期清理")
    parser.add_argument("--check", action="store_true", help="只校验配置与路径，不连任何外部服务")
    parser.add_argument("--profile", default=None,
                        help="仅用于 --check / --once 定位单条业务线；常驻模式同时启动全部业务线")
    parser.add_argument("--log-level", default="INFO", help="日志级别，默认 INFO")
    parser.add_argument("--env-file", default=None, metavar="PATH", help="指定 .env 路径")
    parser.add_argument("--no-env-file", action="store_true", help="完全忽略 .env，只使用进程环境变量")
    args = parser.parse_args(argv)
    if args.once and args.cleanup_only:
        parser.error("--once 不能与 --cleanup-only 同时使用")
    if args.check and (args.once or args.cleanup_only):
        parser.error("--check 不能与 --once / --cleanup-only 同时使用")
    if not 0 <= args.spec <= 4:
        parser.error("--spec 只能是 0（全部）或 1~4")
    if args.spec and not args.once:
        parser.error("--spec 仅在 --once 下有效")
    if args.once and not args.profile:
        parser.error("--once 必须用 --profile 指定要补跑的业务线")
    if args.profile and not (args.once or args.check):
        parser.error("--profile 仅用于 --check / --once 定位单条业务线；常驻模式同时启动全部业务线")
    return args


def parse_trigger_date(raw: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y%m%d000000"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ConfigurationError(f"非法日期 {raw!r}，应为 YYYY-MM-DD / YYYYMMDD / YYYYMMDD000000")


def _task_pipeline(settings: Settings, trigger_time: datetime,
                   cancel_event: threading.Event | None = None,
                   fetch_deadline: datetime | None = None):
    from marketing_qa.clients.model_client import make_model_api
    from marketing_qa.pipeline.fetch import sftp_get
    from marketing_qa.pipeline.generate import generate_qa
    from marketing_qa.pipeline.retry import retry_on_error
    from marketing_qa.pipeline.upload import sftp_put

    cfg = settings.transport_config(trigger_time)
    # 整批次一个 ClientSession：阶段 2 与阶段 3 复用，由 _run_scheduler 收尾关闭；
    # 跨进程配额直接注入客户端，按单次请求取用
    cfg["MODEL_CLIENT"] = make_model_api(cfg, _MODEL_SEMAPHORE.get())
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


async def run_pipeline(settings: Settings, trigger_time: datetime, spec: int = 0) -> None:
    """单次执行：与常驻同业务线共用互斥，按 spec 裁剪流水线，失败上抛。"""
    async with _lock_for(settings.profile):
        fd = await _acquire_batch_lock(settings, strict=True)
        try:
            scheduler = SequentialTaskScheduler()
            tasks, cfg = _task_pipeline(settings, trigger_time)
            if spec:
                tasks = [tasks[spec - 1]]
            scheduler.create_batch(tasks=tasks, trigger_time=trigger_time)
            await _run_scheduler(scheduler, cfg)
        finally:
            await asyncio.to_thread(file_lock.release, fd)


async def _heartbeat_loop(settings: Settings, cancel_event: threading.Event,
                          interval_seconds: float) -> None:
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            if cancel_event.is_set():
                return
            await asyncio.to_thread(batch_status.record_heartbeat, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[%s] 心跳刷新失败（不影响批次）: %s", settings.profile, exc)


async def _run_batch_cycle(settings: Settings,
                           trigger_time: datetime | None = None) -> None:
    """一次常驻/补跑批次：互斥、心跳与结果状态、每批次清理、超期兜底。

    trigger_time 由启动补跑显式传入漏掉的那个窗口；常规调度则按当天唤起时刻推导。
    """
    lock = _lock_for(settings.profile)
    if lock.locked():
        logger.error("[%s] 上一批次尚未结束，跳过本次调度（避免批次重叠与重复回传）",
                     settings.profile)
        batch_status.record_result(settings, "failure", "上一批次尚未结束，跳过本次调度")
        return
    async with lock:
        fd = await _acquire_batch_lock(settings, strict=False)
        if fd is None:
            return
        cancel_event = threading.Event()
        heartbeat_task: asyncio.Task | None = None
        timed_out = False
        try:
            batch_status.record_start(settings)
            heartbeat_task = asyncio.create_task(
                _heartbeat_loop(settings, cancel_event, settings.status_heartbeat_seconds))
            trigger_time = trigger_time or settings.trigger_time(datetime.now())
            max_seconds = batch_budget(settings)
            fetch_deadline = datetime.now() + timedelta(seconds=fetch_budget(settings, max_seconds))
            scheduler = SequentialTaskScheduler()
            tasks, cfg = _task_pipeline(settings, trigger_time, cancel_event, fetch_deadline)
            scheduler.create_batch(tasks=tasks, trigger_time=trigger_time)
            try:
                await asyncio.wait_for(_run_scheduler(scheduler, cfg), timeout=max_seconds)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                timed_out = True
                batch_status.record_result(settings, "failure", f"批次超期: {exc}")
                raise
            except Exception as exc:
                batch_status.record_result(settings, "failure", exc)
                raise
            else:
                batch_status.record_result(settings, "success")
        finally:
            cancel_event.set()
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            try:
                await asyncio.to_thread(
                    cleanup, settings,
                    tmp_max_age_seconds=TMP_MAX_AGE_SECONDS,
                    tmp_scope="profile",
                )
            except Exception as exc:
                logger.warning("[%s] 常驻清理失败: %s", settings.profile, exc)
            if timed_out and settings.cancel_grace_seconds:
                try:
                    await asyncio.sleep(settings.cancel_grace_seconds)
                except asyncio.CancelledError:
                    pass
            await asyncio.to_thread(file_lock.release, fd)


def _recent_due(settings: Settings, now: datetime) -> datetime:
    """最近一次已过的唤起时刻（日线取今日/昨日，月线取本月/上月），不含未来。"""
    if settings.update_day_of_month is None:
        due = datetime(now.year, now.month, now.day,
                       settings.update_hour, settings.update_minute, settings.update_second)
        return due - timedelta(days=1) if now < due else due

    def month_due(year: int, month: int) -> datetime:
        _, last_day = calendar.monthrange(year, month)
        return datetime(year, month, min(settings.update_day_of_month, last_day),
                        settings.update_hour, settings.update_minute, settings.update_second)

    due = month_due(now.year, now.month)
    if now < due:
        year = now.year - 1 if now.month == 1 else now.year
        month = 12 if now.month == 1 else now.month - 1
        due = month_due(year, month)
    return due


async def _catch_up_if_missed(settings: Settings, now: datetime | None = None,
                              attempted: set[str] | None = None) -> None:
    """启动补跑：最近一次窗口已过触发时刻且产物缺失时，立即补跑一次。

    日 / 月调度通用；不引入 last_run 状态机，仅用进程内 guard 保证每条业务线
    最多补一次。批次失败但主产物已落正式名（如回传阶段失败）不在这里重做，
    由告警脚本暴露，再用 ``--once --spec 4`` 定点重传。
    """
    if not settings.catch_up_on_start:
        return
    guard = _CATCH_UP_ATTEMPTED if attempted is None else attempted
    if settings.profile in guard:
        return
    now = now or datetime.now()
    due = _recent_due(settings, now)
    trigger = due + timedelta(seconds=settings.delay_second)
    if now < trigger or (now - trigger).total_seconds() > CATCH_UP_MAX_LATE_SECONDS:
        return
    expected = settings.output_path(trigger)
    if expected.exists() and expected.stat().st_size > 0:
        return
    logger.warning(
        "[%s] 最近窗口触发时刻 %s 已过且产物 %s 缺失，启动时立即补跑一次",
        settings.profile, trigger.strftime("%Y-%m-%d %H:%M:%S"), expected.name)
    guard.add(settings.profile)
    await _run_batch_cycle(settings, trigger_time=trigger)


async def run_scheduled(settings: Settings) -> None:
    await _catch_up_if_missed(settings, attempted=_CATCH_UP_ATTEMPTED)

    async def _cycle():
        await _run_batch_cycle(settings)

    decorated = schedule_at(
        hour=settings.update_hour,
        minute=settings.update_minute,
        second=settings.update_second,
        day_of_month=settings.update_day_of_month,
        heartbeat=lambda: batch_status.record_heartbeat(settings),
        heartbeat_interval=settings.status_heartbeat_seconds,
    )(_cycle)
    await decorated()


async def _supervise_profile(settings: Settings) -> None:
    """单条业务线的监督循环：异常只重启本线，不影响其它业务线。"""
    backoff = SUPERVISOR_BACKOFF_SECONDS
    last_failure = time.monotonic()
    while True:
        try:
            await run_scheduled(settings)
            logger.warning("[%s] 常驻调度正常返回，退出该业务线监督循环", settings.profile)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            now = time.monotonic()
            if now - last_failure >= SUPERVISOR_RESET_SECONDS:
                backoff = SUPERVISOR_BACKOFF_SECONDS
            last_failure = now
            logger.exception(
                "[%s] 常驻调度异常，%ss 后仅重启本业务线（不自动补跑失败批次，"
                "需补跑请执行 --once）: %s", settings.profile, backoff, exc)
            await asyncio.sleep(backoff)
            backoff = min(max(backoff * 2, SUPERVISOR_BACKOFF_SECONDS),
                          SUPERVISOR_MAX_BACKOFF_SECONDS)


async def run_all_scheduled(settings_map: dict[str, Settings]) -> None:
    logger.info("常驻调度启动，同时运行 %d 条业务线：%s",
                len(settings_map), ", ".join(settings_map))
    for settings in settings_map.values():
        batch_status.record_idle(settings)
    for settings in settings_map.values():
        logger.info("[%s] 每%s %02d:%02d:%02d 唤起，+ %ds 触发",
                    settings.profile,
                    f"月 {settings.update_day_of_month} 日"
                    if settings.update_day_of_month is not None else "日",
                    settings.update_hour, settings.update_minute, settings.update_second,
                    settings.delay_second)
    await asyncio.gather(*(_supervise_profile(s) for s in settings_map.values()))


async def run(settings_map: dict[str, Settings], args: argparse.Namespace) -> None:
    first = next(iter(settings_map.values()))
    _MODEL_SEMAPHORE.set(
        model_quota.build(first.local_output_dir, global_model_concurrency(settings_map)))
    if args.check:
        targets = [settings_map[args.profile]] if args.profile else list(settings_map.values())
        now = datetime.now()
        for settings in targets:
            logger.info(
                "配置自检通过：业务线 %s（%s），调度 %02d:%02d:%02d+%ds，批次 %d，"
                "输入 %s，输出 %s，示例 %s → %s",
                settings.profile, settings.profile_obj().description,
                settings.update_hour, settings.update_minute, settings.update_second,
                settings.delay_second, settings.batch_size,
                settings.local_input_dir, settings.local_output_dir,
                settings.input_filename(now), settings.output_filename(now),
            )
            logger.info(
                "[%s] 生效预算：批次上限 %.2fh（理论 %.2fh，受调度周期截断），"
                "取数窗口 %.2fh，回传预留 %.0fs；.part 活跃保护 %ss",
                settings.profile,
                batch_budget(settings) / 3600,
                compute_batch_budget(settings) / 3600,
                fetch_budget(settings) / 3600,
                compute_upload_reserve(settings),
                TMP_MAX_AGE_SECONDS,
            )
        return

    for settings in settings_map.values():
        settings.ensure_directories()

    cleanup_targets = (
        [settings_map[args.profile]]
        if args.once and args.profile in settings_map
        else list(settings_map.values())
    )
    if len(cleanup_targets) == 1:
        await asyncio.to_thread(cleanup, cleanup_targets[0])
    else:
        await asyncio.to_thread(cleanup_many, cleanup_targets)

    if args.cleanup_only:
        return

    if args.once:
        if args.profile and args.profile not in settings_map:
            raise ConfigurationError(
                f"业务线 {args.profile!r} 未启用（MQ_PROFILES 当前为 {', '.join(settings_map)}）")
        settings = settings_map[args.profile]
        trigger_time = parse_trigger_date(args.once)
        logger.info("单次执行：业务线 %s, date=%s, spec=%s",
                    settings.profile, trigger_time.date(), args.spec or "全部")
        await run_pipeline(settings, trigger_time, args.spec)
        return

    await run_all_scheduled(settings_map)


def _classify_failure(exc: BaseException):
    """沿 BatchFailedError.cause / __cause__ 链找出配置或连接类根因。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (ConfigurationError, SftpConnectionError)):
            return current
        cause = getattr(current, "cause", None) or current.__cause__
        current = cause if isinstance(cause, BaseException) else None
    return None


def main(argv: list | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.log_level)

    try:
        if not args.no_env_file:
            loaded = apply_env_file(Path(args.env_file) if args.env_file else None)
            logger.info("已从 .env 加载 %d 项配置", len(loaded))
        else:
            logger.info("已跳过 .env，仅使用进程环境变量")
    except (ConfigurationError, ValueError, OSError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        names = resolve_profiles()
        settings_map = {name: Settings.from_env(profile=name) for name in names}
        for settings in settings_map.values():
            settings.validate(strict=not (args.cleanup_only or args.check))
        if args.profile and args.profile not in settings_map:
            raise ConfigurationError(
                f"业务线 {args.profile!r} 未启用（MQ_PROFILES 当前为 {', '.join(names)}）")
    except (ConfigurationError, ValueError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        asyncio.run(run(settings_map, args))
    except (ConfigurationError, SftpConnectionError) as exc:
        print(f"配置/连接错误: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        classified = _classify_failure(exc)
        if classified is not None:
            print(f"配置/连接错误: {classified}", file=sys.stderr)
            return 2
        logger.exception("运行失败")
        print(f"运行失败: {exc}", file=sys.stderr)
        return 3
    return 0
