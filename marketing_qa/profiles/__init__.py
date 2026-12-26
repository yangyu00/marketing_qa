"""业务线（Profile）：把不同批次作业的差异收敛到一处，供 config 层投影。

当前只有一条平级业务线 ``marketing``（营销策略质检），但注册表机制保留：
新增业务线只需在 ``marketing_qa/profiles/<name>/`` 下给出契约、提示词包与
``build_profile()``，再在 ``_PROFILE_BUILDERS`` 登记一行。

差异集中在四处：提示词包与「行 → 包键」映射、文件名内 14 位时间戳规则、
输入 / 输出后缀、一组 ``SETTING_DEFAULTS`` 差异补丁。平台公共默认集中在
``config/defaults.py``，``profiles`` 不反向依赖 ``config``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Callable, Mapping

from marketing_qa.prompts.registry import PromptRegistry

__all__ = ["Profile", "PROFILE_NAMES", "DEFAULT_PROFILE", "get_profile",
           "day_based_inner_time_str"]

DEFAULT_PROFILE = "marketing"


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
    return build_profile()


_PROFILE_BUILDERS: dict[str, Callable[[], Profile]] = {
    "marketing": _build_marketing,
}
PROFILE_NAMES = tuple(_PROFILE_BUILDERS)


@lru_cache(maxsize=None)
def get_profile(name: str) -> Profile:
    """按名字构造（并缓存）业务线；未知名字抛 ValueError。"""
    builder = _PROFILE_BUILDERS.get(name)
    if builder is None:
        raise ValueError(
            f"未知业务线 MQ_PROFILE={name!r}，可选：{', '.join(PROFILE_NAMES)}"
        )
    profile = builder()
    if profile.name != name:
        raise ValueError(f"业务线名不一致: 请求 {name!r}，构造出 {profile.name!r}")
    return profile
