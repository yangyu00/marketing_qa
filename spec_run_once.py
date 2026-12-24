# -*- coding: utf-8 -*-
import argparse
import os
from datetime import datetime, timedelta

from tasks import marketing_qa, retry_on_error, sftp_get, sftp_put
import asyncio
from config import QA_config, file_config, sftp_connect_config, llm_config
from tools.scheduler import SequentialTaskScheduler


scheduler = SequentialTaskScheduler()


async def main(trigger_date, spec=0):
    trigger_time = datetime.strptime(trigger_date, "%Y-%m-%d")

    transport_cfg = {
        "trigger_time": trigger_time,
        **QA_config,
        **file_config,
        **sftp_connect_config,
        **llm_config
    }

    task_pipeline = [
        (sftp_get, (transport_cfg,), {}),
        (marketing_qa, (transport_cfg,), {}),
        (retry_on_error, (transport_cfg,), {}),
        (sftp_put, (transport_cfg,), {})
    ]
    if spec:
        task_pipeline = [task_pipeline[spec-1]]

    scheduler.create_batch(
        tasks=task_pipeline,
        trigger_time=trigger_time
    )

    # 启动调度器
    await scheduler.start_sync()


if __name__ == "__main__":
    try:
        os.makedirs(file_config["LOCAL_INPUT_DIR"], exist_ok=True)
        os.makedirs(file_config["LOCAL_OUTPUT_DIR"], exist_ok=True)
    except OSError as error:
        print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 创建目录时出错: {error}")

    parser = argparse.ArgumentParser()
    parser.add_argument('--time', '-t',
                        type=str,
                        help="输入格式为 %Y-%m-%d")
    parser.add_argument('--spec',
                        type=int,
                        default=0,
                        help="指定某一任务执行, 从1开始")
    args = parser.parse_args()
    asyncio.run(main(args.time, args.spec))
