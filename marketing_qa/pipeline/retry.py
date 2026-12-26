"""阶段 3：对 ERROR 明细做有限轮重分析。

- 轮数与间隔来自 ``MQ_RETRY_ROUNDS`` / ``MQ_RETRY_INTERVAL_SECONDS``；
- 每轮把成功行追加到主产物、剩余行原子写回 ERROR（ERROR_BAK 轮转）；
- 与阶段 2 共用提示词注册中心、模型客户端、跨进程配额与分块处理流程；
- 主产物改为「流式复制旧内容 + 逐行追加 → .part → os.replace」，仍是原子语义，
  但不再把整个文件读进内存，也不再为每轮重写一份全量字符串列表。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil

from marketing_qa.common.atomic_io import atomic_text_write

from ._batch_process import iter_row_results, tsv_line

logger = logging.getLogger(__name__)


class RetryStageError(RuntimeError):
    """错误行重分析阶段的输入契约或写出失败。"""


async def retry_on_error(config):
    rounds = int(config["RETRY_ROUNDS"])
    interval = float(config["RETRY_INTERVAL_SECONDS"])
    error_path = config["ERROR_PATH"]
    output_path = config["OUTPUT_PATH"]
    bak_path = config["ERROR_BAK_PATH"]
    expected_columns = int(config["INPUT_COLUMN_COUNT"])
    client = config["MODEL_CLIENT"]

    if rounds <= 0 or not os.path.exists(error_path) or os.path.getsize(error_path) == 0:
        logger.info("无 ERROR 行需要重分析")
        return

    logger.info("错误文本重新分析中...，输出至 %s", output_path)
    total_recovered = 0
    for round_no in range(1, rounds + 1):
        if interval > 0:
            await asyncio.sleep(interval)
        recovered = 0
        remaining = 0
        with atomic_text_write(output_path) as csv_file:
            if os.path.exists(output_path):
                with open(output_path, "r", encoding="utf-8") as existing:
                    shutil.copyfileobj(existing, csv_file)
            with atomic_text_write(bak_path) as bak_file:
                async for result in iter_row_results(
                        config, client, error_path, expected_columns,
                        error_cls=RetryStageError):
                    if result.status == "ok":
                        csv_file.write(f"{result.output}\n")
                        recovered += 1
                    else:
                        bak_file.write(tsv_line(result.raw))
                        remaining += 1

        os.replace(bak_path, error_path)
        total_recovered += recovered
        logger.info("第 %d/%d 轮重分析：找回 %d 行，剩余 ERROR %d 行",
                    round_no, rounds, recovered, remaining)
        if remaining == 0:
            break

    logger.info("已完成 ERROR 文件重分析：共找回 %d 行", total_recovered)
