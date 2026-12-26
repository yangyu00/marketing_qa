"""保留期清理：本地输入 / 输出产物与中断残留，保证磁盘有界。

- 命中文件名契约的文件按「文件名内 8 位日期」判断是否过期，不依赖 mtime；
- 匹配正则由 Settings 的命名契约动态生成，覆盖主产物与 ``_ERROR`` /
  ``_ERROR_BAK`` / ``_SKIP`` 三份明细；
- .part / .tmp 中断残留一并清理，默认只清理超过 1 小时的（避免误删另一实例
  正在写的半成品）；tmp_max_age_seconds=0 表示不做年龄保护；
- tmp_scope="profile"（常驻每批次收尾）只清理本业务线命名契约前缀的残留。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

TMP_SUFFIXES = (".part", ".tmp")
TMP_MAX_AGE_SECONDS = 3600
DETAIL_SUFFIXES = ("_ERROR", "_ERROR_BAK", "_SKIP")


def _patterns(settings):
    in_suffix = re.escape(settings.effective_suffix("input"))
    out_suffix = re.escape(settings.effective_suffix("output"))
    tail = "(?:" + "|".join(re.escape(s) for s in DETAIL_SUFFIXES) + ")?"
    return (
        re.compile(rf"^{re.escape(settings.input_prefix)}(\d{{8}})\d{{6}}\.{in_suffix}$"),
        re.compile(rf"^{re.escape(settings.output_prefix_csv)}(\d{{8}})\d{{6}}{tail}\.{out_suffix}$"),
    )


def _is_expired(name: str, patterns, cutoff: str) -> bool:
    for pattern in patterns:
        matched = pattern.match(name)
        if matched and matched.group(1) < cutoff:
            return True
    return False


def _belongs_to_profile(name: str, settings) -> bool:
    """临时残留是否由本业务线的命名契约产生。"""
    return any(name.startswith(prefix) for prefix in
               (settings.input_prefix, settings.output_prefix_csv) if prefix)


def cleanup(settings, now: datetime | None = None,
            tmp_max_age_seconds: float = TMP_MAX_AGE_SECONDS,
            tmp_scope: str = "all") -> dict:
    """执行一次本地清理，返回 removed / candidates / dry_run。"""
    if tmp_scope not in ("all", "profile"):
        raise ValueError(f"未知残留作用域: {tmp_scope!r}")
    now = now or datetime.now()
    cutoff = (now - timedelta(days=settings.retention_days)).strftime("%Y%m%d")
    directories = [settings.local_input_dir, settings.local_output_dir]
    patterns = _patterns(settings)

    candidates: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if path.name.endswith(TMP_SUFFIXES):
                if tmp_scope == "profile" and not _belongs_to_profile(path.name, settings):
                    continue
                age = now.timestamp() - path.stat().st_mtime
                if tmp_max_age_seconds > 0 and age < tmp_max_age_seconds:
                    continue
                candidates.append(path)
            elif _is_expired(path.name, patterns, cutoff):
                candidates.append(path)

    if settings.retention_dry_run:
        logger.info("保留期清理（dry-run）：%d 个候选文件，截止日期 %s", len(candidates), cutoff)
        return {"removed": [], "candidates": [str(p) for p in candidates], "dry_run": True}

    removed: list[str] = []
    for path in candidates:
        try:
            path.unlink()
            removed.append(str(path))
        except OSError as exc:
            logger.warning("清理失败 %s: %s", path, exc)
    logger.info("保留期清理完成：删除 %d 个文件，截止日期 %s", len(removed), cutoff)
    return {"removed": removed, "candidates": [str(p) for p in candidates], "dry_run": False}


def cleanup_many(settings_list, now: datetime | None = None,
                 tmp_max_age_seconds: float = TMP_MAX_AGE_SECONDS) -> dict:
    """一次扫描覆盖多套业务线命名契约，供启动前 / --cleanup-only 使用。"""
    settings_list = list(settings_list)
    if not settings_list:
        return {"removed": [], "candidates": [], "dry_run": False}

    dry_runs = {bool(s.retention_dry_run) for s in settings_list}
    if len(dry_runs) > 1:
        raise ValueError("各业务线 MQ_RETENTION_DRY_RUN 不一致，无法合并清理")
    dry_run = next(iter(dry_runs))
    now = now or datetime.now()

    by_dir: dict[Path, dict[str, object]] = {}
    for settings in settings_list:
        for directory in (settings.local_input_dir, settings.local_output_dir):
            by_dir.setdefault(directory, {})[settings.profile] = settings

    candidates: list[Path] = []
    for directory, owners in by_dir.items():
        if not directory.is_dir():
            continue
        rules = [
            (_patterns(s), (now - timedelta(days=s.retention_days)).strftime("%Y%m%d"))
            for s in owners.values()
        ]
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if path.name.endswith(TMP_SUFFIXES):
                age = now.timestamp() - path.stat().st_mtime
                if tmp_max_age_seconds > 0 and age < tmp_max_age_seconds:
                    continue
                candidates.append(path)
            elif any(_is_expired(path.name, patterns, cutoff)
                     for patterns, cutoff in rules):
                candidates.append(path)

    candidates = list(dict.fromkeys(candidates))
    cutoff = (now - timedelta(days=settings_list[0].retention_days)).strftime("%Y%m%d")
    if dry_run:
        logger.info("保留期清理（dry-run，%d 条命名契约，一次扫描）：%d 个候选文件，截止日期 %s",
                    len({s.profile for s in settings_list}), len(candidates), cutoff)
        return {"removed": [], "candidates": [str(p) for p in candidates], "dry_run": True}

    removed: list[str] = []
    for path in candidates:
        try:
            path.unlink()
            removed.append(str(path))
        except OSError as exc:
            logger.warning("清理失败 %s: %s", path, exc)
    logger.info("保留期清理完成（%d 条命名契约，一次扫描）：删除 %d 个文件，截止日期 %s",
                len({s.profile for s in settings_list}), len(removed), cutoff)
    return {"removed": removed, "candidates": [str(p) for p in candidates], "dry_run": False}
