import asyncio
import os
import sys
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import math
import importlib

from config import QA_config, file_config, llm_config
from tools.read_avl import read_large_fixed_field_csv

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.model_conn import inner_model_api as model_api, async_llm_batch_queries
from tools.utils import async_error_handler
import prompts
from prompts.base_template.base_op import PromptObjectGen


def is_nan(value):
    try:
        return math.isnan(float(value))
    except (ValueError, TypeError):
        return False


def nan_to_empty(value):
    if value is None or (isinstance(value, float) and is_nan(value)):
        return ''

    return value


@async_error_handler(on_error=None)
async def marketing_qa(config):
    importlib.reload(prompts)
    prompt_registry = prompts.prompt_registry

    interval_day = config["INTERVAL_DAY"]
    trigger_time = config["trigger_time"]
    if interval_day:
        previous_day = trigger_time - timedelta(days=int(interval_day))
        file_inner_time_str = f"{previous_day.year}{previous_day.month:02d}{previous_day.day:02d}000000"
    else:
        file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"

    INPUT_PREFIX = config["INPUT_PREFIX"]
    OUTPUT_PREFIX_CSV = config["OUTPUT_PREFIX_CSV"]
    LOCAL_INPUT_DIR = config["LOCAL_INPUT_DIR"]
    LOCAL_OUTPUT_DIR = config["LOCAL_OUTPUT_DIR"]
    BATCH_SIZE = config["BATCH_SIZE"]
    REQUEST_INTERVAL = int(config["REQUEST_INTERVAL"])
    TYPE_IDS = config["TYPE_IDS"]

    # 待质检文件路径
    input_fn = os.path.join(LOCAL_INPUT_DIR, f"{INPUT_PREFIX}{file_inner_time_str}.AVL")
    if not os.path.exists(input_fn):
        return None

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"文件 {input_fn} 解析中...", flush=True)

    # 第一阶段，单条文本分析
    # 1. 创建输出csv文件
    config["CSV_OUTPUT_PATH"] = \
        csv_output_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")
    config["CSV_ERROR_PATH"] = \
        csv_error_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}_ERROR.csv")
    config["CSV_SKIP_PATH"] = \
        csv_skip_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}_SKIP.csv")

    # 输出文件
    # df = pd.DataFrame(columns=["质检类型", "数据日期", "通话日期", "用户号码", "地市名称", "通话流水号",
    #                            "坐席文本", "客户文本", "质检完成时间",
    #                            "res_1", "res_2", "res_3", "res_4", "res_5", "res_6",
    #                            "res_7", "res_8", "res_8", "res_10", "res_11", "res_12",
    #                            "res_13", "res_14", "res_15", "res_16", "res_17", "res_18",
    #                            "res_19", "res_20", "res_21", "res_22", "res_23", "res_24",
    #                            "res_25", "res_26", "res_27", "res_28", "res_29", "res_30"
    #                            ])
    # df.to_csv(csv_output_path, index=False, sep='\t')
    with open(csv_output_path, 'w') as f1, open(csv_error_path, 'w') as f2, open(csv_skip_path, 'w') as f3:
        pass

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"单条对话分析中...，输出至 {csv_output_path}", flush=True)

    with (open(csv_output_path, mode='a', newline='', encoding='utf-8') as csv_file,
          open(csv_error_path, mode='a', newline='', encoding='utf-8') as error_file,
          open(csv_skip_path, mode='a', newline='', encoding='utf-8') as skip_file):
        for chunk_rows in read_large_fixed_field_csv(input_fn, num_fields=38, chunksize=BATCH_SIZE):
            sys_contents = []
            user_contents = []
            outputs = []
            raw_data = []

            df_input = pd.DataFrame(chunk_rows)
            for row in df_input.itertuples():
                try:
                    type_id = str(row[1])[:3]
                    prompt_object: Optional[PromptObjectGen] = prompt_registry.get(type_id)
                    if type_id in TYPE_IDS and prompt_object is not None:
                        qa_input = prompt_object.QaInput(*row[1:])
                        sys_contents.append(prompt_object.sys_prompt)
                        user_contents.append(prompt_object.get_user_prompt(qa_input))
                        outputs.append(prompt_object.QaOutput(qa_input))
                        raw_data.append(row[1:])
                    else:
                        skip_file.write('\t'.join(str(i) for i in row[1:]))
                        skip_file.write('\n')
                except:
                    skip_file.write('\t'.join(str(i) for i in row[1:]))
                    skip_file.write('\n')

            llm_results = await async_llm_batch_queries(model_api, sys_contents, user_contents, REQUEST_INTERVAL)

            for raw_idx, (one_output, one_llm_result) in enumerate(zip(outputs, llm_results)):
                # 如果大模型返回为空，说明生成失败，将原始数据写入错误文档
                if not one_llm_result:
                    error_file.write('\t'.join(str(i) for i in raw_data[raw_idx]))
                    error_file.write('\n')
                    continue
                try:
                    one_output.parse(one_llm_result)
                    csv_file.write(f"{one_output}\n")
                except:
                    error_file.write('\t'.join(str(i) for i in raw_data[raw_idx]))
                    error_file.write('\n')

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"已完成文件解析", flush=True)
    # print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
    #       f"去除 {csv_output_path} 文件的header行", flush=True)
    # df = pd.read_csv(csv_output_path, skiprows=1, header=None, sep='\t', dtype=str)
    # df.to_csv(csv_output_path, index=False, header=False, sep='\t')


if __name__ == "__main__":
    trigger_date = "2025-11-09"
    trigger_time = datetime.strptime(trigger_date, "%Y-%m-%d")

    transport_cfg = {
        "trigger_time": trigger_time,
        **QA_config,
        **file_config,
        **llm_config
    }
    asyncio.run(marketing_qa(transport_cfg))
