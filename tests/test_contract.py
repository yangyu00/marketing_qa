"""空值口径、宽松 JSON 解析与质检输入输出行。"""

from __future__ import annotations

import unittest

from marketing_qa.contract.json_payload import extract_qa_payload
from marketing_qa.contract.normalize import normalize_null
from marketing_qa.contract.qa_io import (MAX_RES_FIELDS, OUTPUT_FIELDS, QaInput,
                                          QaOutput)

FULL_JSON = ('{"res_1":1,"reason_1":"x","得分":100,"打分说明":"x",'
             '"质检1结果":"是","质检1说明":"x","质检2结果":"否","质检2说明":"x",'
             '"业务名称":"x","key_1":1,"key_2":1,"key_3":1,"key_4":1,'
             '"reasons":"[]","判定结果":"合理","判定说明":"x"}')


def make_input(first="301"):
    return QaInput([first, "2026-12-24", "13900000000", "烟台", "flow-1",
                    "坐席文本", "客户文本"] + ["\\N"] * 30 + ["业务定义"])


class ContractTest(unittest.TestCase):
    def test_normalize_null(self):
        for token in ("\\N", "NULL", "null", None):
            self.assertEqual(normalize_null(token), "")
        self.assertEqual(normalize_null("13900000000"), "13900000000")
        self.assertEqual(normalize_null("0"), "0")

    def test_json_candidates(self):
        self.assertEqual(extract_qa_payload(FULL_JSON)["得分"], 100)
        self.assertEqual(extract_qa_payload("<think>thinking</think>```json\n"
                                            + FULL_JSON + "\n```")["res_1"], 1)
        self.assertEqual(extract_qa_payload("答案：" + FULL_JSON.replace('"', '“', 1))["得分"],
                         100)
        self.assertEqual(extract_qa_payload("不是 JSON"), {})
        self.assertEqual(extract_qa_payload(""), {})
        # JSON 之后附带解释文字时取最短合法对象
        self.assertEqual(extract_qa_payload(FULL_JSON + " 以上为结果")["判定结果"], "合理")

    def test_qa_input_prompt_args(self):
        qa = make_input()
        names = ["product_no", "seat_text", "user_text", "complaint_content", "unknown"]
        args = qa.prompt_args(names, {"complaint_content": -1})
        self.assertEqual(args["product_no"], "13900000000")
        self.assertEqual(args["seat_text"], "坐席文本")
        self.assertEqual(args["complaint_content"], "业务定义")
        self.assertEqual(args["unknown"], "")
        self.assertEqual(qa.slot(-2), "\\N")

    def test_qa_output_parse_and_render(self):
        qa = make_input("401-流量包")
        out = QaOutput(qa)
        self.assertTrue(out.is_empty())
        mirror = {"质检1结果": "res_1", "质检1说明": "res_2", "key_1": "res_3"}
        out.parse(FULL_JSON, mirror)
        self.assertFalse(out.is_empty())
        self.assertEqual(out.res_1, "是")
        self.assertEqual(out.res_3, "1")
        self.assertEqual(out.type_, "401-流量包")
        self.assertEqual(out.time, "2026-12-24")
        self.assertEqual(out.seat_text, "")
        self.assertEqual(out.user_text, "")
        line = str(out)
        self.assertEqual(len(line.split("\t")), len(OUTPUT_FIELDS))
        self.assertEqual(len(OUTPUT_FIELDS), 8 + MAX_RES_FIELDS)

    def test_parse_ignores_unknown_output_fields(self):
        out = QaOutput(make_input())
        out.parse('{"res_1":1}', {"res_1": "res_999"})
        self.assertTrue(out.is_empty())


if __name__ == "__main__":
    unittest.main()
