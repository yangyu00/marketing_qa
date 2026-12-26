"""批次预算：把取数 / 回传 / 收尾的时间开销约束在调度周期内。

纯函数，不依赖事件循环与全局状态，供 CLI 与单测共用。原先 ``compute_batch_budget``
在默认契约下返回 25.34h，却配 24h 的日调度周期：取数窗口几乎吃满整天，一旦上游
晚到，次日唤起时进程内锁仍被持有，只能跳过整批次。本模块把「取数窗口」显式压到
调度周期的一个固定比例，其余时间留给生成、重分析与回传。
"""

from __future__ import annotations

from marketing_qa.clients.sftp_client import (AUTH_TIMEOUT, BANNER_TIMEOUT,
                                              CHANNEL_TIMEOUT, CONNECT_TIMEOUT)

FINISH_MARGIN_SECONDS = 300
SFTP_ATTEMPT_IO_OVERHEAD = (CONNECT_TIMEOUT + BANNER_TIMEOUT
                            + AUTH_TIMEOUT + CHANNEL_TIMEOUT)

# 取数窗口最多占「两次唤起间隔」的比例；剩余留给阶段 2~4 与收尾
FETCH_WINDOW_RATIO = 1 / 3


def compute_upload_reserve(settings) -> float:
    """回传侧重试占用的最坏时间预算。"""
    return settings.upload_retry_times * (
        settings.upload_interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD)


def compute_batch_budget(settings) -> float:
    """未截断的理论预算（仅用于自检与容量对照，不直接作为超时上限）。"""
    fetch_budget = (settings.delay_second
                    + settings.retry_times * (settings.interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD))
    return fetch_budget + compute_upload_reserve(settings) + FINISH_MARGIN_SECONDS


def batch_budget(settings) -> float:
    """实际批次上限：不超过两次唤起间隔，并为下一轮调度留出收尾余量。"""
    return min(compute_batch_budget(settings),
               settings.schedule_cycle_seconds() - FINISH_MARGIN_SECONDS)


def fetch_budget(settings, max_seconds: float | None = None) -> float:
    """取数阶段可用秒数：先扣回传预留与收尾，再压到周期比例内。"""
    cap = batch_budget(settings) if max_seconds is None else max_seconds
    remaining = max(0.0, cap - compute_upload_reserve(settings) - FINISH_MARGIN_SECONDS)
    return max(0.0, min(remaining, cap * FETCH_WINDOW_RATIO))
