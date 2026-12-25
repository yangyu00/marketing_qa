import asyncio
import os
import sys
from datetime import datetime
from typing import Optional

import pandas as pd
import importlib

from tools.read_avl import read_large_fixed_field_csv

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.model_conn import inner_model_api as model_api, async_llm_batch_queries
from tools.utils import async_error_handler
import prompts
from prompts.base_template.base_op import PromptObjectGen


@async_error_handler(on_error=None)
async def retry_on_error(config):
    importlib.reload(prompts)
    prompt_registry = prompts.prompt_registry

    BATCH_SIZE = config["BATCH_SIZE"]
    REQUEST_INTERVAL = int(config["REQUEST_INTERVAL"])
    TYPE_IDS = config["TYPE_IDS"]

    # 第一阶段，单条错误文本分析
    # 1. 输出至已创建csv文件中
    csv_output_path = config["CSV_OUTPUT_PATH"]
    csv_error_path = config["CSV_ERROR_PATH"]
    csv_error_bak_path = config["CSV_ERROR_PATH"].replace("ERROR", "ERROR_BAK")
    with open(csv_error_bak_path, 'w') as f1:
        pass

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"错误文本重新分析中...，输出至 {csv_output_path}", flush=True)

    retry_time = 0
    while retry_time < 3:
        with (open(csv_output_path, mode='a', newline='', encoding='utf-8') as csv_file,
              open(csv_error_bak_path, mode='a', newline='', encoding='utf-8') as error_file):

            retry_time += 1
            for chunk_rows in read_large_fixed_field_csv(csv_error_path, num_fields=38, chunksize=BATCH_SIZE):
                await asyncio.sleep(30)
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
                            error_file.write('\t'.join(str(i) for i in row[1:]))
                            error_file.write('\n')
                    except:
                        error_file.write('\t'.join(str(i) for i in row[1:]))
                        error_file.write('\n')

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

        if os.path.exists(csv_error_bak_path):
            os.remove(csv_error_path)
            os.rename(csv_error_bak_path, csv_error_path)

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"已完成error文件解析", flush=True)


if __name__ == "__main__":
    transport_cfg = {'trigger_time': datetime(2025, 11, 9, 0, 0),
     'TYPE_IDS': ['101', '102', '103', '104', '105', '201', '301', '302', '401'], 'BATCH_SIZE': 10, 'ERROR_RETRIES': 2,
     'INTERVAL_DAY': 0, 'INPUT_PREFIX': 'F09243', 'OUTPUT_PREFIX_CSV': 'WA0296',
     'LOCAL_INPUT_DIR': 'D:\\客运个性化工具-AVL\\marketing_qa\\avl_origin',
     'LOCAL_OUTPUT_DIR': 'D:\\客运个性化工具-AVL\\marketing_qa\\output',
     'REMOTE_INPUT_DIR': '/ftpdata2/data_reverse/wangsi', 'REMOTE_OUTPUT_DIR': '/ftpdata2/data_reverse/wangsi',
     'FILE_MAIN_SUFFIX': 'AVL', 'INTERVAL_SECONDS': 600, 'RETRY_TIMES': 120,
     'BASE_URL': 'http://134.84.255.13:23471/v1/chat/completions', 'MODEL_NAME': 'bigdata-deepseek-32B',
     'MODEL_KEY': 'sk-kQaM92wioSWg0KRB_Da-mw',
     'CSV_OUTPUT_PATH': 'D:\\客运个性化工具-AVL\\marketing_qa\\output\\WA029620251109000000.csv',
     'CSV_ERROR_PATH': 'D:\\客运个性化工具-AVL\\marketing_qa\\output\\WA029620251109000000_ERROR.csv',
     'CSV_SKIP_PATH': 'D:\\客运个性化工具-AVL\\marketing_qa\\output\\WA029620251109000000_SKIP.csv'}

    trigger_date = "2025-11-09"
    trigger_time = datetime.strptime(trigger_date, "%Y-%m-%d")
    transport_cfg["trigger_time"] = trigger_time

    asyncio.run(retry_on_error(transport_cfg))
