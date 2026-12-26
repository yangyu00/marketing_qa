"""容器 HEALTHCHECK：区分「进程活着」与「调度/批次仍在推进」。

判定顺序：PID 1 命令行仍为 marketing_qa（无 /proc 的平台跳过）→ 状态目录与
常驻写入侧同源且**目录必须存在**（脱卷 / 挂卷未挂载直接判 unhealthy）→ 目录存在
但尚无状态文件才按启动期判健康 → 交 runtime.status 的统一告警判定（心跳未陈旧 +
可选连续失败阈值，默认 0 关闭）。仅依赖标准库与挂卷内源码，不连外部服务。

默认不传 root 时直接走 ``runtime.status.configured_status_dirs()`` 的 Settings
口径（与写入侧唯一同源）；显式 root 仅供自检 / 告警脚本指定临时目录使用。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from .status import collect_statuses, configured_status_dirs, status_alerts

_PROC_CMDLINE = Path("/proc/1/cmdline")
_UNSET = object()


def check(root=_UNSET, now: datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.now()

    if _PROC_CMDLINE.is_file() and b"marketing_qa" not in _PROC_CMDLINE.read_bytes():
        return False, "PID 1 已不是 marketing_qa 常驻进程"

    root_arg = Path(root) if root is not _UNSET else None
    try:
        dirs = configured_status_dirs(root_arg)
        statuses = collect_statuses(root_arg, now)
    except Exception as exc:
        return False, f"状态目录解析失败: {exc}"
    # 脱卷 / 挂卷未挂载时 collect_statuses 必然为空，不能用「启动期」掩盖：
    # 镜像里仅有的包副本此时根本没有任何状态目录可写。
    if not any(directory.is_dir() for directory in dirs):
        return False, "状态目录不存在（挂卷未挂载或脱卷运行）"
    if not statuses:
        return True, "PID 1 存活；尚无状态文件（启动期）"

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
