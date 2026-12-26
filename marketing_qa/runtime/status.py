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


def status_path(settings) -> Path:
    """本业务线状态文件（与锁文件同目录、不同后缀，互不干扰）。"""
    return settings.local_output_dir / f"{STATUS_PREFIX}{settings.profile}{STATUS_SUFFIX}"


def status_glob() -> str:
    return f"{STATUS_PREFIX}*{STATUS_SUFFIX}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_status(settings) -> dict:
    """读取状态；缺失或损坏一律返回空 dict。"""
    try:
        data = json.loads(status_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def write_status(settings, **fields) -> None:
    """合并字段后原子写回，自动刷新心跳、pid 与 stale 口径。"""
    path = status_path(settings)
    try:
        if not path.parent.is_dir():
            return
        data = read_status(settings)
        data.update(fields)
        data.update({
            "profile": settings.profile,
            "pid": os.getpid(),
            "heartbeat_at": _now(),
            "stale_seconds": float(getattr(settings, "status_stale_seconds",
                                           DEFAULT_STALE_SECONDS)),
        })
        with atomic_text_write(path) as file:
            file.write(json.dumps(data, ensure_ascii=False, sort_keys=True))
    except Exception as exc:
        logger.warning("[%s] 批次状态写入失败（不影响批次）: %s", settings.profile, exc)


def record_start(settings, phase: str = "running") -> None:
    write_status(settings, phase=phase, batch_started_at=_now())


def record_heartbeat(settings) -> None:
    """刷新心跳，落盘按 ``stale_seconds / 3`` 降频，避免频繁 os.replace。"""
    path = status_path(settings)
    if not path.is_file():
        write_status(settings)
        return
    data = read_status(settings)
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
    write_status(settings)


def record_idle(settings) -> None:
    """常驻启动后、尚未进入批次时的基线状态。"""
    write_status(settings, phase="idle", batch_started_at=None)


def record_result(settings, result: str, error: BaseException | str | None = None) -> None:
    """收尾：success 清零连续失败，failure 累加并留下错误摘要。"""
    previous = read_status(settings)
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
    write_status(settings, **fields)
