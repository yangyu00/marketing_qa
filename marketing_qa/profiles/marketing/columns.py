"""marketing 业务线的数据列契约（下游按位置解析，勿随意改顺序）。"""

from __future__ import annotations

from marketing_qa.contract.qa_io import BASE_INPUT_FIELDS, OUTPUT_FIELDS

# 输入 AVL：7 个基础列 + 31 个扩展槽 = 38 列定长 TSV，字段内可含换行
INPUT_COLUMN_COUNT = 38
INPUT_EXTENSION_SLOTS = INPUT_COLUMN_COUNT - len(BASE_INPUT_FIELDS)
# 输出：8 个基础列 + 30 个 res_N 结果列 = 38 列 TSV 无表头
OUTPUT_COLUMN_COUNT = len(OUTPUT_FIELDS)
