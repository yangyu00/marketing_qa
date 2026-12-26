"""原子写、原子下载与批次取消判定：输入输出两侧对称，避免留下能被误判为完整的残缺文件。

临时文件名带 PID 与递增序号，文件名以 ``.part`` 结尾，保留期清理的活跃残留
保护规则生效；序号与远端回传侧同口径（见 clients/sftp_client.py::upload），
避免超时残留的同步下载线程与新一轮重试写同一个半成品。
本模块位于 ``common`` 层，供 ``pipeline`` 与 ``runtime`` 共同向下依赖。
"""

from __future__ import annotations

import contextlib
import itertools
import os
from typing import Callable

# 同进程多次重试不得复用同一个 .part 名（否则上次超时残留的同步写会被误覆盖）
_PART_ATTEMPTS = itertools.count()


def part_path(path) -> str:
    """当前进程专属且每次调用唯一的半成品路径（PID + 序号）。"""
    return f"{path}.{os.getpid()}.{next(_PART_ATTEMPTS)}.part"


def is_cancelled(config) -> bool:
    """批次已被 wait_for 超时/取消。

    唯一的取消判定口径，供同步 IO 开工前与远端回传落正式名前共用；
    ``CANCEL_EVENT`` 由 runtime/batch.py::task_pipeline 注入 transport_config。
    """
    event = config.get("CANCEL_EVENT")
    return event is not None and event.is_set()


@contextlib.contextmanager
def atomic_text_write(path, *, commit: Callable[[], bool] | None = None):
    """产出 .part 文件句柄，正常退出且 ``commit()`` 为真时 os.replace。

    ``commit`` 供「本轮无变化就不重写正式文件」的场景使用（如重分析无找回行）：
    不提交时 .part 与异常路径一样被清理，绝不留下会被误读的半成品。
    """
    tmp = part_path(path)
    committed = False
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as file:
            yield file
        if commit is None or commit():
            os.replace(tmp, path)
            committed = True
    finally:
        if not committed:
            try:
                os.remove(tmp)
            except FileNotFoundError:
                pass


def atomic_download(fetch_to_part, target, cancel_check=None) -> bool:
    """fetch_to_part(part_path) 写临时文件，成功后原子替换到 target。

    已启动的同步 IO 无法中断，但下载完成、``os.replace`` 之前会再查一次取消：
    批次超期取消时只删除 .part，绝不把半成品落为正式输入。
    """
    tmp = part_path(target)
    try:
        fetch_to_part(tmp)
        if cancel_check is not None and cancel_check():
            if os.path.exists(tmp):
                os.remove(tmp)
            return False
        os.replace(tmp, target)
        return True
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
