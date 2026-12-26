"""marketing 业务线的数据列契约（下游按位置解析，勿随意改顺序）。

列数的唯一事实源在 ``marketing_qa/contract/qa_io.py``：输入 38 列由
``7 个基础列 + 31 个扩展槽`` 派生，输出 38 列由 ``8 个基础列 + 30 个 res_N``
派生；本模块只做业务线视角的再导出，不另写一份数字。
"""

from __future__ import annotations

from marketing_qa.contract.qa_io import (
    BASE_INPUT_FIELDS,
    INPUT_COLUMN_COUNT,
    INPUT_EXTENSION_SLOTS,
    OUTPUT_COLUMN_COUNT,
    OUTPUT_FIELDS,
    RES_FIELDS,
)

__all__ = ["BASE_INPUT_FIELDS", "RES_FIELDS", "OUTPUT_FIELDS",
           "INPUT_EXTENSION_SLOTS", "INPUT_COLUMN_COUNT", "OUTPUT_COLUMN_COUNT"]
