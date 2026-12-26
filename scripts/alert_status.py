#!/usr/bin/env python3
"""编排层告警入口：按业务线读 ``.batch.<线>.status``，异常以非零退出码暴露。

常驻模式的批次异常被监督循环吞掉、进程不退出，HEALTHCHECK 又默认不因单线失败
判整体 unhealthy，所以需要编排层主动读状态文件告警。本脚本与 ``runtime/healthcheck.py``
共用同一套状态目录解析口径（``config.env.env_file_path`` + ``resolve_profiles`` +
各线 ``Settings.local_output_dir``），不另猜一份路径。

用法：
    python3 scripts/alert_status.py [--root <项目根>] [--max-consecutive N]
退出码：0 全部正常；1 存在告警；2 参数/路径错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marketing_qa.config.env import env_file_path, parse_env_file  # noqa: E402
from marketing_qa.config.settings import Settings, resolve_profiles  # noqa: E402
from marketing_qa.runtime.status import (DEFAULT_STALE_SECONDS,  # noqa: E402
                                       STATUS_SUFFIX, status_glob)

_PATH_KEYS = ("MQ_PROFILES", "MQ_LOCAL_INPUT_DIR", "MQ_LOCAL_OUTPUT_DIR")


def status_dirs(root: Path | None = None) -> list[Path]:
    """与 HEALTHCHECK 同源；显式 root 时按 <root>/output 判定。"""
    if root is not None:
        return [root / "output"]
    env = {key: value for key, value in parse_env_file(env_file_path()).items()
           if key in _PATH_KEYS}
    env.update({key: value for key, value in os.environ.items() if key in _PATH_KEYS})
    return list(dict.fromkeys(
        Settings.from_env(env, profile=name).local_output_dir
        for name in resolve_profiles(env)))


def evaluate(dirs: list[Path], now: datetime | None = None,
             max_consecutive: int = 1) -> list[str]:
    """返回告警文本列表；空列表表示全部业务线正常。"""
    now = now or datetime.now()
    alerts: list[str] = []
    paths = sorted(path for directory in dirs for path in directory.glob(status_glob()))
    if not paths:
        return ["尚无业务线状态文件（常驻未启动或状态目录解析不一致）"]
    for path in paths:
        profile = path.name[len(".batch."):-len(STATUS_SUFFIX)] if path.name.endswith(STATUS_SUFFIX) else path.name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            alerts.append(f"{profile}: 状态文件无法解析: {exc}")
            continue
        raw = data.get("heartbeat_at")
        if not raw:
            alerts.append(f"{profile}: 缺少 heartbeat_at")
            continue
        try:
            age = (now - datetime.fromisoformat(raw)).total_seconds()
        except (TypeError, ValueError):
            alerts.append(f"{profile}: heartbeat_at 非法: {raw!r}")
            continue
        stale = float(data.get("stale_seconds", DEFAULT_STALE_SECONDS))
        if age > stale:
            alerts.append(f"{profile}: 心跳已陈旧 {age:.0f}s > {stale:.0f}s"
                          f"（phase={data.get('phase')}）")
        failures = int(data.get("consecutive_failures", 0) or 0)
        if failures >= max_consecutive:
            alerts.append(f"{profile}: 连续失败 {failures} 次: {data.get('last_error')}")
    return alerts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按业务线检查批次状态并告警")
    parser.add_argument("--root", type=Path, default=None, help="显式项目根（按 <root>/output 判定）")
    parser.add_argument("--max-consecutive", type=int, default=1,
                        help="连续失败达到该次数即告警，默认 1")
    args = parser.parse_args(argv)
    if args.max_consecutive < 1:
        print("--max-consecutive 必须 >= 1", file=sys.stderr)
        return 2
    try:
        alerts = evaluate(status_dirs(args.root), max_consecutive=args.max_consecutive)
    except Exception as exc:
        print(f"状态目录解析失败: {exc}", file=sys.stderr)
        return 2
    if alerts:
        for line in alerts:
            print(f"ALERT {line}", file=sys.stderr)
        return 1
    print("ok: 各业务线状态正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
