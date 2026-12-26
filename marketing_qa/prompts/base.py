"""公共提示词包抽象。

业务线在自己的 ``profiles/marketing/`` 里构造 ``PromptPackage`` 并静态注册到
``PromptRegistry``；平台层只定义数据结构与渲染协议，不持有任何业务文案或注册实例。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from string import Template
from typing import Mapping

from marketing_qa.contract.qa_io import QaOutput

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PromptPackage:
    """一套质检提示词包：静态文案 + 输入槽位 + 结果键映射。"""

    type_ids: tuple
    sys_prompt: str
    user_prompt_template: Template
    # 模型 JSON 键 → 输出 res_N 字段
    mirror_dict: Mapping = field(default_factory=dict)
    # 模板占位符名 → 输入「从末尾计数」的扩展槽位
    slot_map: Mapping = field(default_factory=dict)
    # 模板占位符在构造时解析一次
    _prompt_args: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "_prompt_args",
                           tuple(self.user_prompt_template.get_identifiers()))

    @property
    def prompt_args(self):
        return self._prompt_args

    def get_user_prompt(self, qa_input) -> str:
        return self.user_prompt_template.substitute(
            **qa_input.prompt_args(self._prompt_args, self.slot_map))

    def make_output(self, qa_input) -> QaOutput:
        return QaOutput(qa_input)

    def parse(self, output: QaOutput, llm_result: str) -> None:
        """解析协议唯一入口：异常必须回滚已写入的 res_N，整行转 ERROR。"""
        try:
            output.parse(llm_result, self.mirror_dict)
        except Exception as exc:
            output.reset_results()
            logger.warning("质检结果解析失败，已回滚部分结果并转入 ERROR: %s", exc)
