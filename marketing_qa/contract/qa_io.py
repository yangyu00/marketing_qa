"""质检输入 / 输出行的公共实现（平台契约层，不含任何业务文案）。

实现为显式的值列表 + 声明式槽位映射：

* ``QaInput`` 持有归一化后的 38 列原始值，按名字提供模板占位符取值；
* ``QaOutput`` 固定 8 个基础列 + 30 个 ``res_N`` 结果列，按 mirror_dict 把
  模型 JSON 键映射成结果列，并给出 ``is_empty()`` 供批次故障保护统计。
"""

from __future__ import annotations

from datetime import datetime

from .json_payload import extract_qa_payload

# 下游按「38 列定长 TSV」解析，模型返回的判定说明里若带 Tab / 换行会直接
# 撕裂列边界与逻辑记录数；写出前统一转义为可见字面量，保证列数恒定。
_OUTPUT_ESCAPES = (("\\", "\\\\"), ("\t", "\\t"), ("\r", "\\r"), ("\n", "\\n"))


def escape_output_value(value) -> str:
    """把任意结果值转成不破坏 TSV 定长契约的单行文本。"""
    text = "" if value is None else str(value)
    for raw, escaped in _OUTPUT_ESCAPES:
        text = text.replace(raw, escaped)
    return text


MAX_RES_FIELDS = 30
BASE_OUTPUT_FIELDS = ("type_", "time", "product_no", "city_name", "flow_num",
                      "seat_text", "user_text", "result_time")
RES_FIELDS = tuple(f"res_{i}" for i in range(1, MAX_RES_FIELDS + 1))
OUTPUT_FIELDS = BASE_OUTPUT_FIELDS + RES_FIELDS

# 输入前 7 列的基础字段名（下游按位置解析，勿随意改顺序）
BASE_INPUT_FIELDS = ("type_", "op_time", "product_no", "city_name", "flow_num",
                     "seat_text", "user_text")

# ---- 列数唯一事实源：38 列由组成项派生，全项目不再硬编码 38 ----
# 输入 = 7 个基础列 + 31 个扩展槽；输出 = 8 个基础列 + 30 个结果列
INPUT_EXTENSION_SLOTS = 31
INPUT_COLUMN_COUNT = len(BASE_INPUT_FIELDS) + INPUT_EXTENSION_SLOTS
OUTPUT_COLUMN_COUNT = len(OUTPUT_FIELDS)


class QaInput:
    """一行输入：保存归一化后的全部字段，不做任何隐式类型转换。"""

    def __init__(self, values):
        self.values = tuple(values)

    def base(self, name: str) -> str:
        """按基础字段名取值；未知名返回空串。"""
        if name not in BASE_INPUT_FIELDS:
            return ""
        index = BASE_INPUT_FIELDS.index(name)
        return self.values[index] if index < len(self.values) else ""

    def slot(self, offset: int) -> str:
        """按「从末尾计数」的槽位取值：-1 = 最后一列。"""
        try:
            return self.values[offset]
        except IndexError:
            return ""

    def prompt_args(self, names, slot_map: dict) -> dict:
        """按模板占位符名生成 substitute 参数：基础字段直取，扩展字段走槽位映射。"""
        result = {}
        for name in names:
            if name in BASE_INPUT_FIELDS:
                result[name] = self.base(name)
            elif name in slot_map:
                result[name] = self.slot(slot_map[name])
            else:
                result[name] = ""
        return result


class QaOutput:
    """一行输出：8 个基础列 + 30 个结果列，TSV 无表头。"""

    def __init__(self, qa_input: QaInput):
        self.type_ = qa_input.base("type_")
        self.time = qa_input.base("op_time")
        self.product_no = qa_input.base("product_no")
        self.city_name = qa_input.base("city_name")
        self.flow_num = qa_input.base("flow_num")
        # 坐席与客户文本刻意不透传，避免下游定长解析被对话文本里的换行/Tab 破坏
        self.seat_text = ""
        self.user_text = ""
        self.result_time = datetime.now()
        for name in RES_FIELDS:
            setattr(self, name, "")

    def parse(self, llm_result: str, mirror_dict: dict) -> None:
        """把模型 JSON 的键按 mirror_dict 映射到 res_N；无法解析时保持空结果。"""
        payload = extract_qa_payload(llm_result)
        for key, field_name in mirror_dict.items():
            if key in payload and field_name in RES_FIELDS:
                value = payload[key]
                setattr(self, field_name, "" if value is None else str(value))

    def reset_results(self) -> None:
        """回滚已写入的部分结果，避免「半截成功行」混入主产物。"""
        for name in RES_FIELDS:
            setattr(self, name, "")

    def is_empty(self) -> bool:
        """所有结果列都为空，说明模型降级或解析失败。"""
        return not any(str(getattr(self, name, "")).strip() for name in RES_FIELDS)

    def __str__(self):
        return "\t".join(escape_output_value(getattr(self, name, ""))
                         for name in OUTPUT_FIELDS)
