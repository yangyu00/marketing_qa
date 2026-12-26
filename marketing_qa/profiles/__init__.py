"""业务线（Profile）：单业务线 marketing 的静态差异描述。

当前仅 ``marketing``（营销策略质检）一条业务线，不预留多业务线扩展：
差异集中在四处——提示词包与「行 → 包键」映射、文件名内 14 位时间戳规则、
输入 / 输出后缀、一组 ``SETTING_DEFAULTS`` 差异补丁。平台公共默认集中在
``config/defaults.py``，``profiles`` 不反向依赖 ``config``。

单线收敛后没有注册表、构造器字典、启用集合与惰性构造：``MARKETING_PROFILE``
在模块导入时一次性构造，配置层直接引用这一份静态描述。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Mapping

from marketing_qa.prompts.registry import PromptRegistry

__all__ = ["Profile", "PROFILE_NAME", "MARKETING_PROFILE",
           "day_based_inner_time_str"]

PROFILE_NAME = "marketing"


def day_based_inner_time_str(trigger_time: datetime) -> str:
    """按日契约共用的 14 位时间戳，如 2026-12-24 → 20261224000000。"""
    return f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"


@dataclass(frozen=True)
class Profile:
    """一条业务线的静态描述。"""

    name: str
    description: str
    prompt_registry: PromptRegistry
    prompt_key: Callable[[list], str]
    file_inner_time_str: Callable[[datetime], str]
    setting_defaults: Mapping = field(default_factory=dict)
    input_column_count: int = 0
    output_column_count: int = 0


def _build_marketing() -> Profile:
    from .marketing import build_profile
    profile = build_profile()
    if profile.name != PROFILE_NAME:
        raise ValueError(f"业务线名不一致: 期望 {PROFILE_NAME!r}，构造出 {profile.name!r}")
    return profile


MARKETING_PROFILE: Profile = _build_marketing()
