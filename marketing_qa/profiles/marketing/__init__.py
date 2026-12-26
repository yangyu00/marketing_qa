"""marketing（营销策略质检）业务线：只描述差异，不承载任何 IO。

平台层 ``config / clients / pipeline / runtime / cli`` 提供调度、取数、回传、
模型会话、日志、锁、原子写与清理；本目录持有提示词包文案、38 列数据契约、
按日文件名时间戳，以及一组 ``SETTING_DEFAULTS`` 差异补丁。
"""

from __future__ import annotations

from .. import Profile, day_based_inner_time_str
from .columns import INPUT_COLUMN_COUNT, OUTPUT_COLUMN_COUNT
from .packages import PACKAGE_TYPE_IDS, prompt_registry

PROFILE_NAME = "marketing"


def prompt_key(values: list) -> str:
    """身份标识在第一列，取前 3 位作为提示词包键（与原 str(row[1])[:3] 等价）。"""
    return str(values[0])[:3]


# 差异补丁：只写与 PLATFORM_SETTING_DEFAULTS 不同的项；
# 契约键不接受同名 MQ_* 环境变量覆盖（env 中出现即报配置错）
SETTING_DEFAULTS = {
    "update_hour": 1,
    "update_minute": 5,
    "type_ids": PACKAGE_TYPE_IDS,
    "input_prefix": "F09243",
    "output_prefix_csv": "WA0296",
    "input_suffix": "AVL",
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi",
    "remote_output_dir": "/ftpdata2/data_reverse/wangsi",
}


def build_profile() -> Profile:
    return Profile(
        name=PROFILE_NAME,
        description="每日营销策略质检（F09243.AVL → WA0296.csv，38 列定长 TSV）",
        prompt_registry=prompt_registry,
        prompt_key=prompt_key,
        file_inner_time_str=day_based_inner_time_str,
        setting_defaults=SETTING_DEFAULTS,
        input_column_count=INPUT_COLUMN_COUNT,
        output_column_count=OUTPUT_COLUMN_COUNT,
    )
