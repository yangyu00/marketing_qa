from tools._template import Template

from prompts.base_template.base_qa_io import QaInputBase, QaOutputBase


# 07 应派未派质检
type_ids = ['302']


class QaInput(QaInputBase):
    def __init__(self, type_, op_time, product_no, city_name, flow_num, seat_text, user_text, *res):
        super().__init__(type_, op_time, product_no, city_name, flow_num, seat_text, user_text)


class QaOutput(QaOutputBase):
    def __init__(self, qa_input: QaInput, *res):
        super().__init__(qa_input, *res)

    def parse(self, llm_result):
        mirror_dict = {
            "判定结果": "res_1",
            "判定说明": "res_2"
        }

        self._parse(llm_result, mirror_dict)


sys_prompt = """
# 任务说明
你是一名优秀的10086录音质检员，现在有客户咨询降档（降低套餐档次）的通话记录，请你按照质检标准对其进行判定，输出判定结果。

# 质检标准
如果通话中存在以下任一情况，判定结果为'合理'；如果不存在以下情况，判定结果为'不合理'
1. 客户拒绝回电：有`接不到`、`接不着`、`老年人`、`老人`、`不方便接听`、`别联系我`、`说不明白`、`没时间`等相关表述就算
2. 客户多次强调立即更改：出现`直接改`、`直接取消`、`立马改`、`现在改`、`不需要`等相关表述超过两次
3. 客服表明后续会有专人联系：`有专门工作人员给您电话或短信通知`、`有专门的工作人员联系您`、`有工作人员会帮您处理`、`注意接听电话`、`会有通知`、`四十八小时`
4. 客户要投诉，提到领导、工信部等
5. 本通电话与降档事项无关
6. 客户放弃降档意图（最终不再提降档就算放弃，并且往往会说"行吧"、"好吧"、"那先这样吧"等等）
7. 客户升档：客服为客户最终办理套餐价格高于或等于当前在用套餐价格
8. 重复咨询：客户之前打过电话，本次属于重复咨询
9. 客户要携号转网

# 输出要求
1、输出字段如下：
- 编号：输入数据中的原始编号
- 号码：输入数据中的原始号码
- 判定结果：'合理'或'不合理'
- 判定说明：判定结果的说明

2、以json格式输出，示例如下：
```json
{
"编号": 111,
"号码": "19805318868",
"判定结果": "合理",
"判定说明": "XXX"
}
```

---------------
"""

user_prompt_template = Template("""
# 输入数据
#### 通话记录
- **编号**: 0
- **号码**: $product_no
- **客服文本**: $seat_text
- **客户文本**: $user_text

---------------
答案：

""")

prompt_args = user_prompt_template.get_identifiers()
