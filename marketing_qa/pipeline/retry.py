"""阶段 3：对 ERROR 明细做有限轮重分析（原 retry_on_error 的工程化版本）。

- 轮数与间隔来自 ``MQ_RETRY_ROUNDS`` / ``MQ_RETRY_INTERVAL_SECONDS``，不再硬编码；
- 每轮把成功行原子追加到主产物、剩余行原子写回 ERROR（ERROR_BAK 轮转）；
- 与阶段 2 共用提示词注册中心、模型客户端与跨进程配额，不重复构造会话黑魔法；
- 主产物追加采用「读旧内容 + 新行 → .part → os.replace」，仍是原子语义。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from marketing_qa.clients.model_client import make_model_api
from marketing_qa.common.atomic_io import atomic_text_write
from marketing_qa.contract.avl_reader import read_fixed_field_tsv
from marketing_qa.contract.normalize import normalize_null
from marketing_qa.contract.qa_io import QaInput
from .generate import _batch_query, _tsv_line

logger = logging.getLogger(__name__)


class RetryStageError(RuntimeError):
    """错误行重分析阶段的输入契约或写出失败。"""


async def retry_on_error(config):
    rounds = int(config["RETRY_ROUNDS"])
    interval = float(config["RETRY_INTERVAL_SECONDS"])
    error_path = config["ERROR_PATH"]
    output_path = config["OUTPUT_PATH"]
    bak_path = config["ERROR_BAK_PATH"]
    batch_size = int(config["BATCH_SIZE"])
    expected_columns = int(config["INPUT_COLUMN_COUNT"])
    prompt_registry = config["PROMPT_REGISTRY"]
    prompt_key = config["PROMPT_KEY"]
    type_ids = config["TYPE_IDS"]

    if rounds <= 0 or not os.path.exists(error_path) or os.path.getsize(error_path) == 0:
        logger.info("无 ERROR 行需要重分析")
        return

    logger.info("错误文本重新分析中...，输出至 %s", output_path)
    client = make_model_api(config)
    total_recovered = 0
    try:
        for round_no in range(1, rounds + 1):
            if interval > 0:
                await asyncio.sleep(interval)
            new_lines: list = []
            remaining = 0
            with atomic_text_write(bak_path) as bak_file:
                for chunk in read_fixed_field_tsv(error_path, expected_columns,
                                                  chunksize=batch_size):
                    packages = []
                    sys_contents = []
                    user_contents = []
                    outputs = []
                    raw_rows = []
                    for row in chunk:
                        if expected_columns and len(row) != expected_columns:
                            raise RetryStageError(
                                f"ERROR 行列数不符: 契约要求 {expected_columns} 列，实际 {len(row)} 列")
                        values = [normalize_null(value) for value in row]
                        key = prompt_key(values)
                        package = prompt_registry.get(key)
                        if key not in type_ids or package is None:
                            bak_file.write(_tsv_line(values))
                            remaining += 1
                            continue
                        qa_input = QaInput(values)
                        packages.append(package)
                        sys_contents.append(package.sys_prompt)
                        user_contents.append(package.get_user_prompt(qa_input))
                        outputs.append(package.make_output(qa_input))
                        raw_rows.append(values)

                    if not sys_contents:
                        continue
                    llm_results = await _batch_query(config, client, sys_contents, user_contents)
                    if len(llm_results) != len(outputs):
                        raise RetryStageError("模型返回条数不符")
                    for package, one_output, result, raw in zip(
                            packages, outputs, llm_results, raw_rows):
                        if result:
                            try:
                                package.parse(one_output, result)
                            except Exception as exc:
                                logger.warning("质检结果解析失败，保留在 ERROR: %s", exc)
                        if one_output.is_empty():
                            bak_file.write(_tsv_line(raw))
                            remaining += 1
                        else:
                            new_lines.append(f"{one_output}\n")

            if new_lines:
                existing = ""
                if os.path.exists(output_path):
                    existing = Path(output_path).read_text(encoding="utf-8")
                with atomic_text_write(output_path) as csv_file:
                    csv_file.write(existing)
                    csv_file.writelines(new_lines)

            os.replace(bak_path, error_path)
            total_recovered += len(new_lines)
            logger.info("第 %d/%d 轮重分析：找回 %d 行，剩余 ERROR %d 行",
                        round_no, rounds, len(new_lines), remaining)
            if remaining == 0:
                break
    finally:
        await client.aclose()

    logger.info("已完成 ERROR 文件重分析：共找回 %d 行", total_recovered)
