"""公共契约工具：空值记号归一化。

``\\N`` / ``NULL`` / ``null`` 在 AVL 中代表空值；读取层对每一列调用本函数，
输出行不会出现 'nan' 或 '\\N'。原项目用 pandas + math.isnan 做推断，
会把数字串变成 float、把长号码变成科学计数法，这里改为纯字符串口径。
"""

from __future__ import annotations

NULL_TOKENS: tuple = ("\\N", "NULL", "null")


def normalize_null(value: str) -> str:
    """空值记号归一化为 ""；其余原样返回（不做 NA 推断、不改类型）。"""
    if value is None or value in NULL_TOKENS:
        return ""
    return value
