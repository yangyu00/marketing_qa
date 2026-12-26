"""容器 HEALTHCHECK：区分「进程活着」与「调度/批次仍在推进」。

判定顺序：PID 1 命令行仍为 marketing_qa（无 /proc 的平台跳过）→ 状态目录与
常驻写入侧同源 → 尚无状态文件则仅凭进程存活判健康 → 交 runtime.status 的统一
告警判定（心跳未陈旧 + 可选连续失败阈值，默认 0 关闭）。仅依赖标准库与挂卷内
源码，不连外部服务。

默认不传 root 时直接走 ``runtime.status.configured_status_dirs()`` 的 Settings
口径（与写入侧唯一同源）；显式 root 仅供自检 / 告警脚本指定临时目录使用。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from .status import collect_statuses, status_alerts

_PROC_CMDLINE = Path("/proc/1/cmdline")
_UNSET = object()


def check(root=_UNSET, now: datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.now()

    if _PROC_CMDLINE.is_file() and b"marketing_qa" not in _PROC_CMDLINE.read_bytes():
        return False, "PID 1 已不是 marketing_qa 常驻进程"

    root_arg = Path(root) if root is not _UNSET else None
    try:
        statuses = collect_statuses(root_arg, now)
    except Exception as exc:
        return False, f"状态目录解析失败: {exc}"
    if not statuses:
        return True, "PID 1 存活；尚无业务线状态文件（启动期）"

    threshold = int(os.environ.get("MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD", "0") or 0)
    alerts = status_alerts(root_arg, now, consecutive_threshold=threshold or None)
    if alerts:
        return False, alerts[0]
    return True, f"PID 1 存活，{len(statuses)} 条业务线心跳新鲜"


def main() -> int:
    ok, reason = check()
    print(f"healthcheck: {'healthy' if ok else 'unhealthy'} - {reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
