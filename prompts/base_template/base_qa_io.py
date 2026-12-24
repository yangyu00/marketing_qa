from abc import ABC, abstractmethod
from datetime import datetime

from tools.utils import json_output_format


class QaInputBase(object):
    def __init__(self, type_, op_time, product_no, city_name, flow_num, seat_text, user_text):

        self.type_ = type_  # INT 质检类型。
        self.op_time = op_time  # DATE 通话日期
        self.product_no = product_no  # VARCHAR(20) 用户号码
        self.city_name = city_name  # VARCHAR(20) 地市名称
        self.flow_num = flow_num  # VARCHAR(200) 通话流水号
        self.seat_text = seat_text  # LONGTEXT 坐席文本
        self.user_text = user_text  # LONGTEXT 用户文本


class QaOutputBase(ABC):
    max_res_fields = 30

    def __init__(self, qa_input, *res):
        # --基础信息字段
        self.type_ = qa_input.type_  # INT 质检类型
        self.time = qa_input.op_time  # DATE 通话日期，--原始数据中的op_time字段
        self.product_no = qa_input.product_no  # VARCHAR(20) 用户号码
        self.city_name = qa_input.city_name  # VARCHAR(20) 地市名称
        self.flow_num = qa_input.flow_num  # VARCHAR(200) 通话流水号
        # self.seat_text = qa_input.seat_text  # TEXT 坐席文本
        # self.user_text = qa_input.user_text  # TEXT 用户文本
        self.seat_text = ""  # TEXT 坐席文本
        self.user_text = ""  # TEXT 用户文本
        # --插入质检结果
        self.result_time = datetime.now()  # TIMESTAMP 质检完成时间

        # --营销质检类结果字段
        for i in range(1, QaOutputBase.max_res_fields + 1):
            # 如果传入的res中有对应的值，则使用该值，否则使用空字符串
            value = res[i - 1] if i - 1 < len(res) else ""
            setattr(self, f"res_{i}", value)

    def _parse(self, llm_result, mirror_dict):
        extract_result = json_output_format(llm_result)
        if not extract_result:
            raise Exception("大模型输出有误，非可解析JSON")

        tmp_result = extract_result if isinstance(extract_result, dict) else {}
        for tmp_key in tmp_result.keys():
            if tmp_key in mirror_dict.keys():
                setattr(self, mirror_dict[tmp_key], tmp_result[tmp_key])


    @abstractmethod
    def parse(self, llm_result):
        ...

    def __str__(self):
        base_fields = [
            "type_",
            "time",
            "product_no",
            "city_name",
            "flow_num",
            "seat_text",
            "user_text",
            "result_time"
        ]

        res_fields = [f"res_{i}" for i in range(1, QaOutputBase.max_res_fields + 1)]

        all_fields = base_fields + res_fields

        field_values = []
        for field_name in all_fields:
            value = getattr(self, field_name, "")
            field_values.append(str(value))

        return "\t".join(field_values)
