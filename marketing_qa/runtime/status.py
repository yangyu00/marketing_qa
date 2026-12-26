"""批次状态与心跳：让「进程存活」与「批次成功」成为两个可判定的信号。

常驻模式下监督循环会吞掉批次异常，进程不退出、退出码 3 与 RestartCount 都不会
出现，HEALTHCHECK 若只探 PID 1 就会长期显示 healthy。本模块在 ``output/`` 下维护
一份 ``.batch.<业务线>.status``：批次开始写 ``phase=running``，期间按
``MQ_STATUS_HEARTBEAT_SECONDS`` 刷新心跳；收尾写 last_result / last_error /
consecutive_failures。写入一律 best-effort，绝不因可观测性影响批次。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from marketing_qa.common.atomic_io import atomic_text_write

logger = logging.getLogger(__name__)

STATUS_PREFIX = ".batch."
STATUS_SUFFIX = ".status"
DEFAULT_STALE_SECONDS = 300
# 常驻写入侧使用无后缀分片；一次性补跑用独立分片，结束后移除，避免
# 与常驻心跳互相覆盖，也不给 status_alerts 留下陈旧噪声
STATUS_OWNER_RESIDENT = "resident"
STATUS_OWNER_ONCE = "once"


def status_path(settings, owner: str = STATUS_OWNER_RESIDENT) -> Path:
    """本业务线状态文件（与锁文件同目录、不同后缀，互不干扰）。

    ``owner`` 区分执行者：常驻为 ``.batch.<线>.status``，补跑为
    ``.batch.<线>.once.status``，两者都命中 status_glob()。
    """
    suffix = "" if owner == STATUS_OWNER_RESIDENT else f".{owner}"
    return settings.local_output_dir / f"{STATUS_PREFIX}{settings.profile}{suffix}{STATUS_SUFFIX}"


def status_glob() -> str:
    return f"{STATUS_PREFIX}*{STATUS_SUFFIX}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_status(settings, owner: str = STATUS_OWNER_RESIDENT) -> dict:
    """读取状态；缺失或损坏一律返回空 dict。"""
    try:
        data = json.loads(status_path(settings, owner).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def write_status(settings, owner: str = STATUS_OWNER_RESIDENT, **fields) -> None:
    """合并字段后原子写回，自动刷新心跳、pid 与 stale 口径。"""
    path = status_path(settings, owner)
    try:
        if not path.parent.is_dir():
            return
        data = read_status(settings, owner)
        data.update(fields)
        data.update({
            "profile": settings.profile,
            "owner": owner,
            "pid": os.getpid(),
            "heartbeat_at": _now(),
            "stale_seconds": float(getattr(settings, "status_stale_seconds",
                                           DEFAULT_STALE_SECONDS)),
        })
        with atomic_text_write(path) as file:
            file.write(json.dumps(data, ensure_ascii=False, sort_keys=True))
    except Exception as exc:
        logger.warning("[%s] 批次状态写入失败（不影响批次）: %s", settings.profile, exc)


def record_start(settings, phase: str = "running",
                owner: str = STATUS_OWNER_RESIDENT) -> None:
    write_status(settings, owner, phase=phase, batch_started_at=_now())


def record_heartbeat(settings, owner: str = STATUS_OWNER_RESIDENT) -> None:
    """刷新心跳，落盘按 ``stale_seconds / 3`` 降频，避免频繁 os.replace。"""
    path = status_path(settings, owner)
    if not path.is_file():
        write_status(settings, owner)
        return
    data = read_status(settings, owner)
    min_interval = float(getattr(settings, "status_stale_seconds",
                                 DEFAULT_STALE_SECONDS)) / 3
    raw = data.get("heartbeat_at")
    if raw:
        try:
            age = (datetime.now() - datetime.fromisoformat(raw)).total_seconds()
            if age < min_interval:
                return
        except (TypeError, ValueError):
            pass
    write_status(settings, owner)


def record_idle(settings, owner: str = STATUS_OWNER_RESIDENT) -> None:
    """常驻启动后、尚未进入批次时的基线状态。"""
    write_status(settings, owner, phase="idle", batch_started_at=None)


def remove_status(settings, owner: str) -> None:
    """移除一次性执行者的状态分片（补跑收尾用），避免留下陈旧心跳。"""
    try:
        status_path(settings, owner).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("[%s] 状态分片清理失败（不影响批次）: %s", settings.profile, exc)


def record_result(settings, result: str, error: BaseException | str | None = None,
                  owner: str = STATUS_OWNER_RESIDENT) -> None:
    """收尾：success 清零连续失败，failure 累加并留下错误摘要。"""
    previous = read_status(settings, owner)
    consecutive = int(previous.get("consecutive_failures", 0) or 0)
    fields = {
        "phase": "idle",
        "batch_started_at": None,
        "last_result": result,
        "last_error": None,
    }
    now = _now()
    if result == "success":
        consecutive = 0
        fields["last_success_at"] = now
    elif result == "failure":
        consecutive += 1
        fields["last_failure_at"] = now
        fields["last_error"] = str(error)[:500] if error else None
    fields["consecutive_failures"] = consecutive
    write_status(settings, owner, **fields)


# ---- 编排侧共用口径：目录解析与告警判定只在此定义一次 ----
_PATH_ENV_KEYS = ("MQ_PROFILES", "MQ_LOCAL_OUTPUT_DIR")


def configured_status_dirs(root: Path | None = None) -> list[Path]:
    """状态目录唯一解析点，供 HEALTHCHECK 与 scripts/alert_status.py 共用。

    合并 .env 与进程环境中的路径键，显式 root 优先；目录拼接直接复用
    ``config.settings.resolve_local_dir``（与写入侧同一份规则），不再为 root
    分支另写一份，也不必为取一个目录构造整套 Settings。
    """
    from marketing_qa.config.env import env_file_path, parse_env_file
    from marketing_qa.config.settings import PROJECT_ROOT, resolve_local_dir, resolve_profiles

    env = {key: value for key, value in parse_env_file(env_file_path()).items()
           if key in _PATH_ENV_KEYS}
    env.update({key: value for key, value in os.environ.items()
                if key in _PATH_ENV_KEYS})
    base = Path(root) if root is not None else PROJECT_ROOT
    return list(dict.fromkeys(
        resolve_local_dir(env, "MQ_LOCAL_OUTPUT_DIR", base=base)
        for _ in resolve_profiles(env)))


def _orphan_once_shard(path: Path, now: datetime) -> bool:
    """补跑容器被强杀后残留的 once 分片：超过 2 个陈旧周期即视为孤儿。"""
    if f".{STATUS_OWNER_ONCE}{STATUS_SUFFIX}" not in path.name:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data.get("heartbeat_at")
        if not raw:
            return True
        age = (now - datetime.fromisoformat(raw)).total_seconds()
        stale = float(data.get("stale_seconds", DEFAULT_STALE_SECONDS))
        return age > max(stale * 2, 600)
    except (OSError, ValueError, TypeError):
        return True


def collect_statuses(root: Path | None = None,
                     now: datetime | None = None) -> list[Path]:
    """HEALTHCHECK 与告警共用的分片枚举；顺带回收孤儿 once 分片。

    补跑正常收尾会自行 remove_status；只有 OOM / docker kill 这类强杀才会留下
    分片。若不回收，心跳陈旧后会让常驻容器被判 unhealthy 且持续告警。
    """
    now = now or datetime.now()
    result: list[Path] = []
    for directory in configured_status_dirs(root):
        for path in sorted(directory.glob(status_glob())):
            if _orphan_once_shard(path, now):
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("陈旧补跑状态分片清理失败（不影响批次）: %s: %s",
                                   path.name, exc)
                continue
            result.append(path)
    return result


def status_alerts(root: Path | None = None, now: datetime | None = None,
                  consecutive_threshold: int | None = None) -> list[str]:
    """统一的心跳陈旧 / 连续失败判定；空列表表示全部业务线正常。

    consecutive_threshold 为 None 时只判心跳（HEALTHCHECK 默认关闭连续失败阈值），
    设为 N 时连续失败达到 N 次即告警，并附带补跑建议。
    """
    now = now or datetime.now()
    alerts: list[str] = []
    for path in collect_statuses(root, now):
        name = path.name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            alerts.append(f"状态文件 {name} 无法解析: {exc}")
            continue
        raw = data.get("heartbeat_at")
        if not raw:
            alerts.append(f"{name} 缺少 heartbeat_at")
            continue
        try:
            heartbeat = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            alerts.append(f"{name} 的 heartbeat_at 非法: {raw!r}")
            continue
        stale = float(data.get("stale_seconds", DEFAULT_STALE_SECONDS))
        age = (now - heartbeat).total_seconds()
        if age > stale:
            alerts.append(f"{name} 心跳已陈旧 {age:.0f}s > {stale:.0f}s"
                          f"（phase={data.get('phase')}）")
        if consecutive_threshold:
            failures = int(data.get("consecutive_failures", 0) or 0)
            if failures >= consecutive_threshold:
                alerts.append(
                    f"{name} 连续失败 {failures} 次: {data.get('last_error')}"
                    "（建议 --once --profile <业务线> 补跑）")
    return alerts
