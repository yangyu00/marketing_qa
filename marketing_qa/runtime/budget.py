"""批次预算：把取数 / 回传 / 收尾的时间开销约束在调度周期内。

纯函数，不依赖事件循环与全局状态，供 CLI 与单测共用。「取数窗口」被显式压到
调度周期的一个固定比例，其余时间留给生成、重分析与回传；生效轮询次数由该
窗口派生，名义 RETRY_TIMES 仅作理论容量对照。
"""

from __future__ import annotations

from marketing_qa.clients.sftp_client import SFTP_TIMEOUT_TOTAL

FINISH_MARGIN_SECONDS = 300
# 单次取数尝试的 IO 开销：与 sftp_client 的固定超时合计同源，不在此重算
SFTP_ATTEMPT_IO_OVERHEAD = SFTP_TIMEOUT_TOTAL

# 取数窗口最多占批次上限的比例；剩余留给阶段 2~4 与收尾
FETCH_WINDOW_RATIO = 1 / 3
# 整批上限最多占调度周期的比例，给下一轮唤起留足确定的收尾空隙，
# 避免上游晚到时批次几乎吃满整天
MAX_CYCLE_RATIO = 2 / 3


def compute_upload_reserve(settings) -> float:
    """回传侧重试占用的最坏时间预算。"""
    return settings.upload_retry_times * (
        settings.upload_interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD)


def compute_model_reserve(settings) -> float:
    """生成 + 重分析阶段的保守时间预留。

    配置里没有行数，这里按「每轮最坏串行调用」给上界：轮数含阶段 2，
    每轮至多 model_max_retries 次、每次至多 model_timeout_seconds 秒。
    仅用于容量对照，实际仍被 batch_budget 的周期比例截断。
    """
    rounds = settings.retry_rounds + 1
    return (rounds * max(1, settings.model.max_retries)
            * settings.model.timeout_seconds
            + settings.retry_rounds * settings.retry_interval_seconds)


def compute_batch_budget(settings) -> float:
    """未截断的理论预算（仅用于自检与容量对照，不直接作为超时上限）。"""
    fetch_seconds = (settings.delay_second
                     + settings.retry_times * (settings.interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD))
    return (fetch_seconds + compute_model_reserve(settings)
            + compute_upload_reserve(settings) + FINISH_MARGIN_SECONDS)


def batch_budget(settings) -> float:
    """实际批次上限：压在调度周期的 MAX_CYCLE_RATIO 内并留收尾余量。"""
    cycle = settings.schedule_cycle_seconds()
    return min(compute_batch_budget(settings), cycle * MAX_CYCLE_RATIO,
               cycle - FINISH_MARGIN_SECONDS)


def attempt_seconds(settings) -> float:
    """单次取数尝试的保守耗时：轮询间隔 + 固定 IO 开销。

    与 ``compute_batch_budget`` 的理论预算同口径，供生效轮询截断和日志分母使用。
    """
    return float(settings.interval_seconds) + SFTP_ATTEMPT_IO_OVERHEAD


def effective_fetch_retries(settings, max_seconds: float | None = None) -> int:
    """生效轮询次数：把名义 RETRY_TIMES 截断到取数窗口能容纳的尝试次数。

    名义 ``retry_times`` 只用于理论容量对照；分母必须连同每次 SFTP 握手的固定
    超时一起算，否则「生效次数 × 实际单次耗时」会超出取数窗口，日志分母与
    ``FETCH_DEADLINE`` 看似一致实则对不上。
    """
    window = fetch_budget(settings, max_seconds)
    per_attempt = attempt_seconds(settings)
    if per_attempt <= 0 or window <= 0:
        return 0
    return min(int(settings.retry_times), int(window // per_attempt))


def fetch_budget(settings, max_seconds: float | None = None) -> float:
    """取数阶段可用秒数：先扣回传预留与收尾，再压到批次上限的 FETCH_WINDOW_RATIO 内。"""
    cap = batch_budget(settings) if max_seconds is None else max_seconds
    remaining = max(0.0, cap - compute_upload_reserve(settings) - FINISH_MARGIN_SECONDS)
    return max(0.0, min(remaining, cap * FETCH_WINDOW_RATIO))
