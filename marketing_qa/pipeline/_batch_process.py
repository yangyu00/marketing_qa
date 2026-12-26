"""流水线公共分块处理：读契约 TSV → 选提示词包 → 并发调用模型 → 解析。

``generate_qa``（阶段 2）与 ``retry_on_error``（阶段 3）原先各有一份相似度
0.62 的循环，差别只在写出目标。本模块把「读入 + 渲染 + 调用 + 解析」收敛为
单一异步生成器，两阶段只保留各自的写入策略与统计口径。

同步 TSV 读取（含 38 列重组）逐块放到线程池，避免阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from marketing_qa.clients.model_client import async_llm_batch_queries
from marketing_qa.contract.avl_reader import read_fixed_field_tsv
from marketing_qa.contract.normalize import normalize_null
from marketing_qa.contract.qa_io import QaInput, QaOutput

logger = logging.getLogger(__name__)

__all__ = ["RowResult", "tsv_line", "batch_query", "iter_row_results"]


def tsv_line(values) -> str:
    return "\t".join(str(value) for value in values) + "\n"


async def batch_query(config, client, sys_contents, user_contents) -> list:
    """一个分块只占一次跨进程配额，块内并发由 ModelClient 的进程内信号量限流。"""
    quota = config.get("BATCH_QUOTA")
    if quota is None:
        return await async_llm_batch_queries(client, sys_contents, user_contents)
    async with quota:
        return await async_llm_batch_queries(client, sys_contents, user_contents)


@dataclass(frozen=True)
class RowResult:
    """一行处理结果；status 决定调用方写到哪份明细。"""

    raw: tuple
    output: QaOutput | None
    status: str  # "skip" | "empty" | "ok"


def _next_chunk(iterator):
    """供 asyncio.to_thread 调用：文件读取与 38 列重组都发生在线程池。"""
    return next(iterator, None)


async def iter_row_results(config, client, source_path, expected_columns, *, error_cls):
    """按块产出 RowResult，跳过行 / 空结果行的 output 为 None。

    error_cls 由调用方给出（阶段 2 用 PipelineResultError，阶段 3 用
    RetryStageError），使契约违规保留各自的异常类型与退出码归因。
    """
    batch_size = int(config["BATCH_SIZE"])
    type_ids = config["TYPE_IDS"]
    registry = config["PROMPT_REGISTRY"]
    prompt_key = config["PROMPT_KEY"]

    iterator = read_fixed_field_tsv(source_path, expected_columns, chunksize=batch_size)
    while True:
        chunk = await asyncio.to_thread(_next_chunk, iterator)
        if chunk is None:
            return
        packages, sys_contents, user_contents, outputs, raw_rows = [], [], [], [], []
        skipped: list[tuple] = []
        for row in chunk:
            if expected_columns and len(row) != expected_columns:
                raise error_cls(
                    f"输入列数不符: 契约要求 {expected_columns} 列，实际 {len(row)} 列"
                    f"（文件 {source_path}）")
            values = [normalize_null(value) for value in row]
            key = prompt_key(values)
            package = registry.get(key)
            if key not in type_ids or package is None:
                skipped.append(tuple(values))
                continue
            qa_input = QaInput(values)
            packages.append(package)
            sys_contents.append(package.sys_prompt)
            user_contents.append(package.get_user_prompt(qa_input))
            outputs.append(package.make_output(qa_input))
            raw_rows.append(tuple(values))

        for raw in skipped:
            yield RowResult(raw, None, "skip")
        if not sys_contents:
            continue
        llm_results = await batch_query(config, client, sys_contents, user_contents)
        if len(llm_results) != len(outputs):
            raise error_cls(
                f"模型返回条数不符: 期望 {len(outputs)}，实际 {len(llm_results)}")
        for package, one_output, one_llm_result, raw in zip(
                packages, outputs, llm_results, raw_rows):
            if one_llm_result:
                try:
                    package.parse(one_output, one_llm_result)
                except Exception as exc:
                    logger.warning("质检结果解析失败，转入 ERROR: %s", exc)
            yield RowResult(raw, one_output,
                            "empty" if one_output.is_empty() else "ok")
