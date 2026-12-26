"""阶段 2：逐条质检并原子写出主产物 / ERROR / SKIP 三份明细。

- 路径与凭据统一来自 transport_config，任务侧不读环境变量、不读全局单例；
- 读取层用 ``contract/avl_reader.py`` 按 38 列定长重组字段内换行，
  并按契约统一校验列数、归一化 ``\\N`` / NULL / null，不做 NA 推断；
- 提示词包由静态注册中心按第一列前 3 位给出，未纳入的类型写入 SKIP；
- 模型返回为空、解析失败或结果列全空的行写入 ERROR，交给阶段 3 重分析；
- 三份产物都先写 .part 再原子 replace，异常时清理半成品；
- 无可处理行直接失败，不落 0 字节正式产物；空结果比例超阈值判批次失败。
"""

from __future__ import annotations

import logging
import os

from marketing_qa.clients.model_client import async_llm_batch_queries, make_model_api
from marketing_qa.common.atomic_io import atomic_text_write
from marketing_qa.contract.avl_reader import read_fixed_field_tsv
from marketing_qa.contract.normalize import normalize_null
from marketing_qa.contract.qa_io import QaInput

logger = logging.getLogger(__name__)


class PipelineResultError(RuntimeError):
    """输入缺失、列数不符、无可处理行或空结果超标。"""


def _tsv_line(values) -> str:
    return "\t".join(str(value) for value in values) + "\n"


async def _batch_query(config, client, sys_contents, user_contents) -> list:
    """一个分块只占一次跨进程配额，块内并发由 ModelClient 的进程内信号量限流。"""
    quota = config.get("BATCH_QUOTA")
    if quota is None:
        return await async_llm_batch_queries(client, sys_contents, user_contents)
    async with quota:
        return await async_llm_batch_queries(client, sys_contents, user_contents)


async def generate_qa(config):
    prompt_registry = config["PROMPT_REGISTRY"]
    prompt_key = config["PROMPT_KEY"]

    input_path = config["INPUT_PATH"]
    output_path = config["OUTPUT_PATH"]
    error_path = config["ERROR_PATH"]
    skip_path = config["SKIP_PATH"]
    batch_size = int(config["BATCH_SIZE"])
    type_ids = config["TYPE_IDS"]
    expected_columns = int(config["INPUT_COLUMN_COUNT"])
    max_empty_ratio = float(config["MAX_EMPTY_QA_RATIO"])

    if not os.path.exists(input_path):
        raise PipelineResultError(f"输入文件不存在: {input_path}")

    logger.info("文件 %s 解析中...", input_path)
    logger.info("单条对话分析中...，输出至 %s", output_path)

    client = make_model_api(config)
    expected_rows = 0
    skipped_rows = 0
    output_rows = 0
    empty_rows = 0

    try:
        with (atomic_text_write(output_path) as csv_file,
              atomic_text_write(error_path) as error_file,
              atomic_text_write(skip_path) as skip_file):
            for chunk in read_fixed_field_tsv(input_path, expected_columns,
                                              chunksize=batch_size):
                packages = []
                sys_contents = []
                user_contents = []
                outputs = []
                raw_rows = []

                for row in chunk:
                    if expected_columns and len(row) != expected_columns:
                        raise PipelineResultError(
                            f"输入列数不符: 契约要求 {expected_columns} 列，"
                            f"实际 {len(row)} 列（文件 {input_path}）")
                    values = [normalize_null(value) for value in row]
                    key = prompt_key(values)
                    package = prompt_registry.get(key)
                    if key not in type_ids or package is None:
                        skipped_rows += 1
                        logger.warning("质检类型 %s 未纳入处理，跳过该行", key)
                        skip_file.write(_tsv_line(values))
                        continue
                    qa_input = QaInput(values)
                    packages.append(package)
                    sys_contents.append(package.sys_prompt)
                    user_contents.append(package.get_user_prompt(qa_input))
                    outputs.append(package.make_output(qa_input))
                    raw_rows.append(values)
                    expected_rows += 1

                if not sys_contents:
                    continue
                llm_results = await _batch_query(config, client, sys_contents, user_contents)
                if len(llm_results) != len(outputs):
                    raise PipelineResultError(
                        f"模型返回条数不符: 期望 {len(outputs)}，实际 {len(llm_results)}")
                for package, one_output, one_llm_result, raw in zip(
                        packages, outputs, llm_results, raw_rows):
                    if one_llm_result:
                        try:
                            package.parse(one_output, one_llm_result)
                        except Exception as exc:
                            logger.warning("质检结果解析失败，转入 ERROR: %s", exc)
                    if one_output.is_empty():
                        empty_rows += 1
                        error_file.write(_tsv_line(raw))
                        continue
                    csv_file.write(f"{one_output}\n")
                    output_rows += 1

            if expected_rows == 0:
                raise PipelineResultError(
                    f"输入文件无符合契约的可处理行（跳过 {skipped_rows} 行），拒绝写出空结果")
            if empty_rows / expected_rows > max_empty_ratio:
                raise PipelineResultError(
                    f"空质检结果比例超标: {empty_rows}/{expected_rows} 行为空，"
                    f"阈值 {max_empty_ratio:.0%}，疑似模型服务故障，拒绝回传")
    finally:
        await client.aclose()

    logger.info("已完成文件解析：跳过 %d 行，输出 %d 行（转 ERROR %d 行），原子写出 %s",
                skipped_rows, output_rows, empty_rows, output_path)
