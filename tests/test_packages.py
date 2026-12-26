"""静态提示词注册中心、文案冻结与槽位/结果键映射。"""

from __future__ import annotations

import unittest

from marketing_qa.contract.qa_io import QaInput
from marketing_qa.profiles import get_profile
from marketing_qa.profiles.marketing import packages
from marketing_qa.profiles.marketing.text import qa01, qa03, qa05, qa06, qa07
from marketing_qa.prompts.registry import PromptRegistry


class PackagesTest(unittest.TestCase):
    def test_registry_covers_all_contract_types(self):
        registry = get_profile("marketing").prompt_registry
        self.assertEqual(sorted(k for k, _ in registry.list_packages()),
                         sorted(packages.PACKAGE_TYPE_IDS))
        self.assertEqual(len(packages.PACKAGE_TYPE_IDS), 9)

    def test_duplicate_registration_rejected(self):
        registry = PromptRegistry()
        registry.register(packages.prompt_registry.get("101"))
        with self.assertRaises(ValueError):
            registry.register(packages.prompt_registry.get("101"))

    def test_text_is_frozen(self):
        self.assertIn("模组升档未告知原资费", qa01.SYS_PROMPT)
        self.assertIn("营销机会", qa03.SYS_PROMPT)
        self.assertIn("质检1：客户退订意图识别", qa05.SYS_PROMPT)
        self.assertIn("要素1", qa06.SYS_PROMPT)
        self.assertIn("客户拒绝回电", qa07.SYS_PROMPT)

    def test_template_args_have_declared_slots(self):
        registry = get_profile("marketing").prompt_registry
        for _, package in registry.list_packages():
            with self.subTest(package=package.type_ids):
                for name in package.prompt_args:
                    self.assertTrue(name in ("type_", "op_time", "product_no", "city_name",
                                            "flow_num", "seat_text", "user_text")
                                   or name in package.slot_map, name)

    def test_user_prompt_renders_without_placeholders(self):
        registry = get_profile("marketing").prompt_registry
        values = ["301", "2026-12-24", "13900000000", "烟台", "flow-1",
                  "坐席文本", "客户文本"] + ["\\N"] * 30 + ["尾列业务定义"]
        qa = QaInput(values)
        for key in ("101", "201", "301", "302", "401"):
            package = registry.get(key)
            with self.subTest(key=key):
                prompt = package.get_user_prompt(qa)
                self.assertNotIn("$", prompt)
                self.assertIn("坐席文本", prompt)

    def test_mirror_dict_targets_are_res_fields(self):
        from marketing_qa.contract.qa_io import RES_FIELDS
        registry = get_profile("marketing").prompt_registry
        import re
        for _, package in registry.list_packages():
            values = list(package.mirror_dict.values())
            self.assertTrue(any(v in RES_FIELDS for v in values))
            for value in values:
                self.assertRegex(value, r"^res_\d+$")

    def test_qa01_mirror_covers_30_pairs(self):
        package = packages.prompt_registry.get("101")
        self.assertEqual(package.mirror_dict["res_1"], "res_1")
        self.assertEqual(package.mirror_dict["reason_1"], "res_2")
        self.assertEqual(package.mirror_dict["res_30"], "res_59")
        self.assertEqual(len(package.mirror_dict), 60)


if __name__ == "__main__":
    unittest.main()
