"""平台级公共默认：所有业务线一致的项只在此定义一次。

``config/settings.py`` 的三个 dataclass 直接引用本表作为字段默认值，
``_SETTINGS_DEFAULTS`` / ``_MODEL_DEFAULTS`` / ``_SFTP_DEFAULTS`` 由
``dataclasses.fields()`` 派生；业务线的 ``SETTING_DEFAULTS`` 只写与本表
不同的项（差异补丁）。
"""

from __future__ import annotations

from typing import Mapping

PLATFORM_SETTING_DEFAULTS: Mapping = {
    # ---- Settings 字段 ----
    "update_second": 0,
    "update_day_of_month": None,
    "delay_second": 300,
    "batch_size": 5,
    "file_main_suffix": "csv",
    "input_suffix": "",
    "output_suffix": "",
    "interval_seconds": 600,
    "retry_times": 120,
    "upload_retry_times": 3,
    "upload_interval_seconds": 60,
    "model_concurrency": 5,
    "catch_up_on_start": True,
    "retention_days": 30,
    "retention_dry_run": False,
    # 故障保护：空质检结果占比超过该比例即判批次失败、不回传
    "max_empty_qa_ratio": 0.2,
    # 错误行重分析：轮数与轮内间隔（原项目硬编码 3 轮 / 30 秒）
    "retry_rounds": 3,
    "retry_interval_seconds": 30,
    # ---- 可观测性与取消收尾 ----
    "status_heartbeat_seconds": 60,
    "status_stale_seconds": 300,
    "cancel_grace_seconds": 5,
    # ---- 子配置字段（SftpSettings / ModelSettings）----
    "sftp_port": 22,
    "model_temperature": 0.5,
    "model_timeout_seconds": 120.0,
    "model_max_retries": 3,
}
