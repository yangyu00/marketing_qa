# -*- coding: utf-8 -*-
import os
from datetime import datetime, timedelta
from tasks import marketing_qa, retry_on_error, sftp_get, sftp_put
import asyncio
from config import scheduler_config, QA_config, file_config, sftp_connect_config, llm_config
from tools.scheduler import schedule_at, SequentialTaskScheduler


scheduler = SequentialTaskScheduler()


@schedule_at(hour=scheduler_config["UPDATE_HOUR"],
             minute=scheduler_config["UPDATE_MINUTE"],
             second=scheduler_config["UPDATE_SECOND"],
             day_of_month=scheduler_config["UPDATE_DAY_OF_MONTH"])
async def main():
    # 设置触发时间, 延时n秒触发
    now = datetime.now()
    trigger_time = datetime(
        now.year, now.month, now.day,
        scheduler_config["UPDATE_HOUR"],
        scheduler_config["UPDATE_MINUTE"],
        scheduler_config["UPDATE_SECOND"]
    ) + timedelta(seconds=scheduler_config["DELAY_SECOND"])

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

    scheduler.create_batch(
        tasks=task_pipeline,
        trigger_time=trigger_time
    )

    # 启动调度器
    await scheduler.start_async()


if __name__ == "__main__":
    try:
        os.makedirs(file_config["LOCAL_INPUT_DIR"], exist_ok=True)
        os.makedirs(file_config["LOCAL_OUTPUT_DIR"], exist_ok=True)
    except OSError as error:
        print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 创建目录时出错: {error}")

    asyncio.run(main())

