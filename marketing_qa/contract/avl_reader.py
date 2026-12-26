"""AVL 定长字段 TSV 读取器（标准库，正确处理字段内换行）。

上游 AVL 是「一行 38 列、Tab 分隔、无表头、无引号」，但坐席/客户文本、
业务定义等字段里可能含换行符，导致物理行数远多于逻辑记录数。读取器按
``num_fields`` 重组字段：新物理行的第一个片段先并入上一行最后一个字段，
余下片段再依次追加，凑够一个完整记录才产出。

**刻意保留的口径**：只在累计片段数 ``> num_fields`` 时切分，始终留一个
「待定记录」不切出——否则下一物理行若是续行，已被 yield 的记录就无法
把续行并回自己的最后一个字段。文件末尾才把待定记录收尾。

与 csv.reader 的区别：csv 模块要求引号包裹才能表达字段内换行，上游文件
没有引号，因此本读取器不能用 csv.reader 替代。
"""

from __future__ import annotations

import logging
from typing import Iterator

logger = logging.getLogger(__name__)


def read_fixed_field_tsv(file_path, num_fields: int = 38, sep: str = "\t",
                         chunksize: int = 1000) -> Iterator[list]:
    """按 chunksize 产出逻辑记录，每条记录是 num_fields 个字符串的列表。"""
    if num_fields < 1 or chunksize < 1:
        raise ValueError("num_fields 与 chunksize 必须大于等于 1")

    buffer: list = []
    current_row_parts: list = []

    with open(file_path, "r", encoding="utf-8") as file:
        for line in file:
            line = line.rstrip("\n")
            if not line:  # 跳过空行
                continue
            parts = line.split(sep)

            if not current_row_parts:
                current_row_parts = parts
            elif len(parts) == 1:
                # 最后一列（或中间列）存在换行：单片段续行并入最后一个字段
                current_row_parts[-1] = current_row_parts[-1] + "\n" + parts[0]
            elif len(current_row_parts) < num_fields and len(parts) < num_fields:
                # 中间列存在换行：首片段并入上一行末字段，其余依次追加
                current_row_parts[-1] = current_row_parts[-1] + "\n" + parts[0]
                current_row_parts.extend(parts[1:])
            else:
                current_row_parts.extend(parts)

            while len(current_row_parts) > num_fields:
                buffer.append(current_row_parts[:num_fields])
                current_row_parts = current_row_parts[num_fields:]
                if len(buffer) >= chunksize:
                    yield buffer
                    buffer = []

            if len(buffer) >= chunksize:
                yield buffer
                buffer = []

        if buffer:
            yield buffer
            buffer = []

        # 收尾：把最后一条待定记录按 num_fields 切出
        if current_row_parts and len(current_row_parts) >= num_fields:
            while len(current_row_parts) >= num_fields:
                buffer.append(current_row_parts[:num_fields])
                current_row_parts = current_row_parts[num_fields:]
            if buffer:
                yield buffer
        if current_row_parts:
            logger.warning("文件末尾有 %d 个不完整字段被丢弃: %s",
                           len(current_row_parts), file_path)
