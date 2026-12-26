"""阶段 3：对 ERROR 明细做有限轮重分析。

- 轮数与间隔来自 ``MQ_RETRY_ROUNDS`` / ``MQ_RETRY_INTERVAL_SECONDS``；
- 每轮把成功行追加到主产物、剩余行原子写回 ERROR（ERROR_BAK 轮转）；
- 无找回行的轮次不重写任何正式文件：ERROR 集合不变，跳过主产物全量复制与明细轮转；
- 与阶段 2 共用提示词注册中心、模型客户端、跨进程配额与分块处理流程；
- 有找回行时主产物按「流式复制旧内容 + 逐行追加 → .part → os.replace」原子写出；
- 收尾判定 ``MQ_MAX_EMPTY_QA_RATIO``：重分析之后仍超阈值则抛错阻止回传，
  但保留主产物 / ERROR 明细，供 ``--spec 3`` 继续重分析或 ``--spec 4`` 定点重传。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil

from marketing_qa.common.atomic_io import atomic_text_write
from marketing_qa.contract.avl_reader import read_fixed_field_tsv

from ._batch_process import iter_row_results, tsv_line

logger = logging.getLogger(__name__)


class RetryStageError(RuntimeError):
    """错误行重分析阶段的输入契约、比例守卫或写出失败。"""


def _count_rows(path, columns: int) -> int:
    """按定长列重组统计逻辑记录数；明细字段内可含换行，不能按物理行计数。"""
    if not os.path.exists(path):
        return 0
    try:
        return sum(len(chunk) for chunk in read_fixed_field_tsv(path, columns))
    except (OSError, ValueError) as exc:
        raise RetryStageError(f"统计明细行数失败 {path}: {exc}") from exc


def _empty_ratio_guard(config) -> None:
    """重分析后的最后一道回传闸门：空结果占比超阈值则不回传、但保留产物。"""
    max_empty_ratio = float(config["MAX_EMPTY_QA_RATIO"])
    remaining = _count_rows(config["ERROR_PATH"], int(config["INPUT_COLUMN_COUNT"]))
    produced = _count_rows(config["OUTPUT_PATH"], int(config["OUTPUT_COLUMN_COUNT"]))
    total = produced + remaining
    if total and remaining / total > max_empty_ratio:
        raise RetryStageError(
            f"重分析后空质检结果仍超标: {remaining}/{total} 行为空，阈值 "
            f"{max_empty_ratio:.0%}，疑似模型服务故障，拒绝回传；已保留主产物与 "
            "ERROR 明细，可用 --once --spec 3 继续重分析或 --spec 4 定点重传")
    logger.info("空结果占比守卫通过：主产物 %d 行，剩余 ERROR %d 行，占比 %.1f%%（阈值 %.0f%%）",
                produced, remaining, (remaining / total * 100) if total else 0.0,
                max_empty_ratio * 100)


async def retry_on_error(config):
    rounds = int(config["RETRY_ROUNDS"])
    interval = float(config["RETRY_INTERVAL_SECONDS"])
    error_path = config["ERROR_PATH"]
    output_path = config["OUTPUT_PATH"]
    bak_path = config["ERROR_BAK_PATH"]
    expected_columns = int(config["INPUT_COLUMN_COUNT"])
    client = config["MODEL_CLIENT"]

    if not os.path.exists(error_path) or os.path.getsize(error_path) == 0:
        logger.info("无 ERROR 行需要重分析")
        return

    logger.info("错误文本重新分析中...，输出至 %s", output_path)
    total_recovered = 0
    for round_no in range(1, rounds + 1):
        if interval > 0:
            await asyncio.sleep(interval)
        recovered = 0
        remaining = 0
        # commit 在 contextmanager 退出时读取 recovered 的最终值：本轮无找回行则
        # 主产物与 ERROR 明细都不提交，.part 直接清理，省掉一次全量复制与轮转。
        with atomic_text_write(output_path, commit=lambda: recovered > 0) as csv_file:
            if os.path.exists(output_path):
                with open(output_path, "r", encoding="utf-8") as existing:
                    shutil.copyfileobj(existing, csv_file)
            with atomic_text_write(bak_path, commit=lambda: recovered > 0) as bak_file:
                async for result in iter_row_results(
                        config, client, error_path, expected_columns,
                        error_cls=RetryStageError):
                    if result.status == "ok":
                        csv_file.write(f"{result.output}\n")
                        recovered += 1
                    else:
                        bak_file.write(tsv_line(result.raw))
                        remaining += 1

        if not recovered:
            logger.info("第 %d/%d 轮重分析无找回行，跳过主产物与 ERROR 明细重写",
                        round_no, rounds)
            continue
        os.replace(bak_path, error_path)
        total_recovered += recovered
        logger.info("第 %d/%d 轮重分析：找回 %d 行，剩余 ERROR %d 行",
                    round_no, rounds, recovered, remaining)
        if remaining == 0:
            break

    logger.info("已完成 ERROR 文件重分析：共找回 %d 行", total_recovered)
    _empty_ratio_guard(config)
