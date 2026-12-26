"""容器 HEALTHCHECK：区分「进程活着」与「调度/批次仍在推进」。

判定顺序：PID 1 命令行仍为 marketing_qa（无 /proc 的平台跳过）→ 状态目录与
常驻写入侧同源 → 尚无状态文件则仅凭进程存活判健康 → 每条业务线心跳未陈旧 →
可选连续失败阈值（默认 0 关闭）。仅依赖标准库与挂卷内源码，不连外部服务。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .status import DEFAULT_STALE_SECONDS, status_glob

_PROC_CMDLINE = Path("/proc/1/cmdline")
_UNSET = object()

_PATH_ENV_KEYS = ("MQ_PROFILES", "MQ_LOCAL_INPUT_DIR", "MQ_LOCAL_OUTPUT_DIR")


def _configured_status_dirs() -> list[Path]:
    """与常驻写入侧同源：合并 .env 与进程环境中的路径键后构造各线 Settings。"""
    from marketing_qa.config.env import env_file_path, parse_env_file
    from marketing_qa.config.settings import Settings, resolve_profiles

    env = {key: value for key, value in parse_env_file(env_file_path()).items()
           if key in _PATH_ENV_KEYS}
    env.update({key: value for key, value in os.environ.items()
                if key in _PATH_ENV_KEYS})
    return list(dict.fromkeys(
        Settings.from_env(env, profile=name).local_output_dir
        for name in resolve_profiles(env)))


def _status_dirs(root) -> list[Path]:
    if root is _UNSET:
        return _configured_status_dirs()
    root = Path(root or os.environ.get("MARKETING_QA_PROJECT_ROOT") or Path.cwd())
    return [root / "output"]


def check(root=_UNSET, now: datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.now()

    if _PROC_CMDLINE.is_file() and b"marketing_qa" not in _PROC_CMDLINE.read_bytes():
        return False, "PID 1 已不是 marketing_qa 常驻进程"

    try:
        dirs = _status_dirs(root)
    except Exception as exc:
        return False, f"状态目录解析失败: {exc}"

    statuses = sorted(path for directory in dirs
                      for path in directory.glob(status_glob()))
    if not statuses:
        return True, "PID 1 存活；尚无业务线状态文件（启动期）"

    threshold = int(os.environ.get("MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD", "0") or 0)
    for path in statuses:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            return False, f"状态文件 {path.name} 无法解析: {exc}"
        raw = data.get("heartbeat_at")
        if not raw:
            return False, f"{path.name} 缺少 heartbeat_at"
        try:
            heartbeat = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return False, f"{path.name} 的 heartbeat_at 非法: {raw!r}"
        stale = float(data.get("stale_seconds", DEFAULT_STALE_SECONDS))
        age = (now - heartbeat).total_seconds()
        if age > stale:
            return False, (f"{path.name} 心跳已陈旧 {age:.0f}s > {stale:.0f}s"
                           f"（phase={data.get('phase')}）")
        if threshold and int(data.get("consecutive_failures", 0) or 0) >= threshold:
            return False, (f"{path.name} 连续失败 "
                           f"{data.get('consecutive_failures')} 次: {data.get('last_error')}")
    return True, f"PID 1 存活，{len(statuses)} 条业务线心跳新鲜"


def main() -> int:
    ok, reason = check()
    print(f"healthcheck: {'healthy' if ok else 'unhealthy'} - {reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
