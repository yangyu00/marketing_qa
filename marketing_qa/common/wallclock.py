"""按墙上钟分片等待的公共实现（取数等待与调度空闲等待共用）。

每片都按 ``datetime.now()`` 重算剩余，天然覆盖时钟跳变与唤醒过早；只有
「本应到点的最后一片」睡完仍未到点时才回调告警，普通心跳分片保持静默。
调用方只负责各自的超时口径与告警文案，不再各维护一份分片循环。
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime
from typing import Callable


async def wait_until_wall_clock(
    target: datetime,
    *,
    slice_seconds: float = 0,
    deadline: datetime | None = None,
    on_slice: Callable | None = None,
    on_overslept: Callable[[float], None] | None = None,
) -> bool:
    """等待到 ``target``；返回是否真正到点（False = 被 ``deadline`` 截断）。

    ``slice_seconds<=0`` 时按整段剩余一次睡完；``on_slice`` 在每片之后调用，
    可返回 awaitable（如心跳刷新）；``on_overslept`` 收到重新计算的剩余秒数。
    """
    while True:
        now = datetime.now()
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            return True
        step = remaining if slice_seconds <= 0 else min(remaining, slice_seconds)
        if deadline is not None:
            step = min(step, (deadline - now).total_seconds())
        if step <= 0:
            return False

        final_slice = step >= remaining
        await asyncio.sleep(step)
        if on_slice is not None:
            result = on_slice()
            if inspect.isawaitable(result):
                await result
        if final_slice:
            overslept = (target - datetime.now()).total_seconds()
            if overslept > 0:
                if on_overslept is not None:
                    on_overslept(overslept)
                continue
            return True
