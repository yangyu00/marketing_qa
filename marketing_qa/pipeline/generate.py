"""阶段 2：逐条质检并原子写出主产物 / ERROR / SKIP 三份明细。

- 路径与凭据统一来自 transport_config，任务侧不读环境变量、不读全局单例；
- 读取 / 渲染 / 调用 / 解析由 ``pipeline/_batch_process.py`` 统一承担（与阶段 3 共用）；
- 模型客户端由 CLI 在批次入口创建一次，generate 与 retry 跨阶段复用同一会话；
- 三份产物都先写 .part 再原子 replace，异常时清理半成品；
- 无可处理行直接失败，不落 0 字节正式产物；空结果比例超阈值判批次失败。
"""

from __future__ import annotations

import logging
import os

from marketing_qa.common.atomic_io import atomic_text_write

from ._batch_process import iter_row_results, tsv_line

logger = logging.getLogger(__name__)


class PipelineResultError(RuntimeError):
    """输入缺失、列数不符、无可处理行或空结果超标。"""


async def generate_qa(config):
    input_path = config["INPUT_PATH"]
    output_path = config["OUTPUT_PATH"]
    error_path = config["ERROR_PATH"]
    skip_path = config["SKIP_PATH"]
    expected_columns = int(config["INPUT_COLUMN_COUNT"])
    max_empty_ratio = float(config["MAX_EMPTY_QA_RATIO"])
    client = config["MODEL_CLIENT"]

    if not os.path.exists(input_path):
        raise PipelineResultError(f"输入文件不存在: {input_path}")

    logger.info("文件 %s 解析中...", input_path)
    logger.info("单条对话分析中...，输出至 %s", output_path)

    skipped_rows = 0
    output_rows = 0
    empty_rows = 0
    expected_rows = 0

    with (atomic_text_write(output_path) as csv_file,
          atomic_text_write(error_path) as error_file,
          atomic_text_write(skip_path) as skip_file):
        async for result in iter_row_results(
                config, client, input_path, expected_columns,
                error_cls=PipelineResultError):
            if result.status == "skip":
                skipped_rows += 1
                logger.warning("质检类型 %s 未纳入处理，跳过该行", result.raw[0][:3])
                skip_file.write(tsv_line(result.raw))
                continue
            expected_rows += 1
            if result.status == "empty":
                empty_rows += 1
                error_file.write(tsv_line(result.raw))
                continue
            csv_file.write(f"{result.output}\n")
            output_rows += 1

        if expected_rows == 0:
            raise PipelineResultError(
                f"输入文件无符合契约的可处理行（跳过 {skipped_rows} 行），拒绝写出空结果")
        if empty_rows / expected_rows > max_empty_ratio:
            raise PipelineResultError(
                f"空质检结果比例超标: {empty_rows}/{expected_rows} 行为空，"
                f"阈值 {max_empty_ratio:.0%}，疑似模型服务故障，拒绝回传")

    logger.info("已完成文件解析：跳过 %d 行，输出 %d 行（转 ERROR %d 行），原子写出 %s",
                skipped_rows, output_rows, empty_rows, output_path)
