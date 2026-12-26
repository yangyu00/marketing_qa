#!/usr/bin/env python3
"""编排层告警入口：按业务线读 ``.batch.<线>.status``，异常以非零退出码暴露。

常驻模式的批次异常被监督循环吞掉、进程不退出，HEALTHCHECK 又默认不因单线失败
判整体 unhealthy，所以需要编排层主动读状态文件告警。目录解析与心跳/连续失败
判定全部复用 ``runtime.status``，与 HEALTHCHECK 严格同源，不另猜一份口径。

用法：
    python3 scripts/alert_status.py [--root <项目根>] [--max-consecutive N]
    ./run.sh alert                        # 容器内等价入口
退出码：0 全部正常；1 存在告警；2 参数/路径错误。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marketing_qa.runtime import status as batch_status  # noqa: E402


def status_dirs(root: Path | None = None) -> list[Path]:
    """状态目录解析复用 runtime.status.configured_status_dirs。"""
    return batch_status.configured_status_dirs(root or ROOT)


def evaluate(root: Path | None = None, now: datetime | None = None,
             max_consecutive: int = 1) -> list[str]:
    """返回告警文本列表；空列表表示全部业务线正常。

    默认以脚本所在项目根解析（而非进程 cwd），保证从任意目录调用时与常驻写入侧
    看到同一份状态目录；``--root`` 仍可显式覆盖。
    """
    root = root or ROOT
    if not batch_status.collect_statuses(root):
        dirs = ", ".join(str(path) for path in status_dirs(root))
        return [f"尚无业务线状态文件（常驻未启动或状态目录解析不一致）；状态目录: {dirs}"]
    return batch_status.status_alerts(root, now, consecutive_threshold=max_consecutive)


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
        alerts = evaluate(args.root, max_consecutive=args.max_consecutive)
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
