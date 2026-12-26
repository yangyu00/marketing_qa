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
import signal
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from .clients.sftp_client import SftpConnectionError
from .config.env import apply_env_file
from .config.settings import ConfigurationError, Settings, resolve_profiles
from .runtime import batch, model_quota
from .runtime import status as batch_status
from .runtime.budget import batch_budget, compute_batch_budget, compute_upload_reserve, fetch_budget
from .runtime.logging_conf import configure_logging
from .runtime.retention import TMP_MAX_AGE_SECONDS, cleanup, cleanup_many
from .runtime.scheduler import schedule_at

logger = logging.getLogger(__name__)

SUPERVISOR_BACKOFF_SECONDS = 1
SUPERVISOR_MAX_BACKOFF_SECONDS = 60
SUPERVISOR_RESET_SECONDS = 3600
CATCH_UP_MAX_LATE_SECONDS = 3 * 24 * 3600

_CATCH_UP_ATTEMPTED: set[str] = set()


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


async def run_pipeline(settings: Settings, trigger_time: datetime, spec: int = 0) -> None:
    """单次执行：与常驻共用同一条批次链路，只裁剪 spec 与状态分片。"""
    await batch.execute_batch(
        settings, trigger_time, spec=spec, strict=True,
        status_owner=batch_status.STATUS_OWNER_ONCE)


async def _run_batch_cycle(settings: Settings,
                           trigger_time: datetime | None = None) -> None:
    """一次常驻批次；trigger_time 由启动补跑显式传入漏掉的那个窗口。"""
    await batch.execute_batch(
        settings, trigger_time or settings.trigger_time(datetime.now()),
        strict=False, status_owner=batch_status.STATUS_OWNER_RESIDENT)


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
    model_quota.set_quotas({
        name: model_quota.build(
            settings.local_output_dir, settings.model_concurrency, name=name,
            acquire_timeout=settings.model.timeout_seconds
            * max(1, settings.model.max_retries))
        for name, settings in settings_map.items()
    })
    if args.check:
        from .config.settings import PROJECT_ROOT
        if not ((PROJECT_ROOT / "pyproject.toml").is_file()
                or (PROJECT_ROOT / "marketing_qa" / "__init__.py").is_file()):
            raise ConfigurationError(
                f"项目根 {PROJECT_ROOT} 下未找到 pyproject.toml 或 marketing_qa/ 包，"
                "请显式设置 MQ_PROJECT_ROOT 指向项目根")
        logger.info("项目根自检通过：%s", PROJECT_ROOT)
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


async def _run_with_graceful_shutdown(main_coro) -> None:
    """SIGTERM / SIGINT 触发主任务取消，让批次 finally 走完收尾后再退出。

    容器 ``docker stop`` 先发 SIGTERM：取消会沿 ``run_all_scheduled`` →
    ``_supervise_profile`` → ``execute_batch`` 传播，后者 set 取消事件、停心跳、
    跑保留期清理、释放 fcntl 锁，并给残留同步 IO 留 ``cancel_grace_seconds``。
    重复信号只生效一次，避免二次取消打断 finally。
    """
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(main_coro)
    stop_requested = False

    def _request_stop() -> None:
        nonlocal stop_requested
        if stop_requested:
            return
        stop_requested = True
        logger.warning("收到终止信号，触发优雅取消（等待批次收尾）")
        task.cancel()

    signals = (signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        try:
            loop.add_signal_handler(sig, _request_stop)
        except (NotImplementedError, RuntimeError, ValueError):
            logger.debug("信号 %s 无法注册处理器，已跳过", sig)
    try:
        await task
    except asyncio.CancelledError:
        logger.info("优雅取消完成，进程正常退出")
    finally:
        for sig in signals:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass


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
        asyncio.run(_run_with_graceful_shutdown(run(settings_map, args)))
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
