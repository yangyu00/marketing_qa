"""marketing 业务线的静态提示词包注册。

每套包声明三样东西：覆盖的质检类型、输入扩展槽位映射、模型 JSON 键 → 输出
res_N 的结果键映射。文案逐字保存在 ``text/`` 下，契约与文案互不污染。
"""

from __future__ import annotations

from marketing_qa.contract.qa_io import RES_FIELDS
from marketing_qa.prompts.base import PromptPackage
from marketing_qa.prompts.registry import PromptRegistry

from .text import qa01, qa03, qa05, qa06, qa07

QA01_TYPE_IDS = ("101", "102", "103", "104", "105")
QA03_TYPE_IDS = ("201",)
QA05_TYPE_IDS = ("401",)
QA06_TYPE_IDS = ("301",)
QA07_TYPE_IDS = ("302",)

# 输出契约只有 res_1..res_30 共 30 列，每个行为占「结果 + 说明」两列，
# 故 qa01 最多承载 15 个行为；文案当前声明 7 个违规行为，余量留给扩展。
# 不再生成 res_31..res_60 —— 那 30 项过去会被 QaOutput.parse 静默丢弃。
QA01_MAX_BEHAVIORS = 15
_QA01_MIRROR_DICT = {
    key: value
    for i in range(1, QA01_MAX_BEHAVIORS + 1)
    for key, value in ((f"res_{i}", f"res_{2 * i - 1}"), (f"reason_{i}", f"res_{2 * i}"))
}

_QA03_MIRROR_DICT = {"得分": "res_1", "打分说明": "res_2"}
_QA05_MIRROR_DICT = {
    "质检1结果": "res_1", "质检1说明": "res_2",
    "质检2结果": "res_3", "质检2说明": "res_4", "业务名称": "res_5",
}
_QA06_MIRROR_DICT = {
    "key_1": "res_1", "key_2": "res_2", "key_3": "res_3",
    "key_4": "res_4", "reasons": "res_5",
}
_QA07_MIRROR_DICT = {"判定结果": "res_1", "判定说明": "res_2"}

# 扩展槽位：模板占位符 → 输入「从末尾计数」的列（-1 即最后一列）
_QA01_SLOTS = {"pending_qc_number": -1}
_QA05_SLOTS = {"seat_text_2": -3, "user_text_2": -2, "business_definition": -1}
_QA06_SLOTS = {"complaint_content": -1}

def _validate_mirror(mirror, label) -> None:
    """结果键映射必须落在输出列契约内，越界一律显式报错。"""
    invalid = sorted(value for value in mirror.values() if value not in RES_FIELDS)
    if invalid:
        raise ValueError(f"提示词包 {label} 的结果键映射超出输出列契约: {invalid}")


prompt_registry = PromptRegistry()

for _package in (
    PromptPackage(QA01_TYPE_IDS, qa01.SYS_PROMPT, qa01.USER_PROMPT_TEMPLATE,
                  _QA01_MIRROR_DICT, _QA01_SLOTS),
    PromptPackage(QA03_TYPE_IDS, qa03.SYS_PROMPT, qa03.USER_PROMPT_TEMPLATE,
                  _QA03_MIRROR_DICT),
    PromptPackage(QA05_TYPE_IDS, qa05.SYS_PROMPT, qa05.USER_PROMPT_TEMPLATE,
                  _QA05_MIRROR_DICT, _QA05_SLOTS),
    PromptPackage(QA06_TYPE_IDS, qa06.SYS_PROMPT, qa06.USER_PROMPT_TEMPLATE,
                  _QA06_MIRROR_DICT, _QA06_SLOTS),
    PromptPackage(QA07_TYPE_IDS, qa07.SYS_PROMPT, qa07.USER_PROMPT_TEMPLATE,
                  _QA07_MIRROR_DICT),
):
    _validate_mirror(_package.mirror_dict, _package.type_ids[0])
    prompt_registry.register(_package)
    del _package

PACKAGE_TYPE_IDS = frozenset(
    QA01_TYPE_IDS + QA03_TYPE_IDS + QA05_TYPE_IDS + QA06_TYPE_IDS + QA07_TYPE_IDS
)

__all__ = ["prompt_registry", "PACKAGE_TYPE_IDS",
           "QA01_TYPE_IDS", "QA03_TYPE_IDS", "QA05_TYPE_IDS",
           "QA06_TYPE_IDS", "QA07_TYPE_IDS"]
