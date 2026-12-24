# -*- coding: utf-8 -*-
import gc
import os
import traceback
from datetime import datetime, timedelta
import paramiko
import asyncio


async def sftp_get(config):
    """每天固定时间激活，并尝试拉取远端文件"""
    await asyncio.sleep(3)
    trigger_time = config["trigger_time"]
    interval_seconds = config["INTERVAL_SECONDS"]
    retry_times = config["RETRY_TIMES"]
    INPUT_PREFIX = config["INPUT_PREFIX"]
    REMOTE_INPUT_DIR = config["REMOTE_INPUT_DIR"]
    LOCAL_INPUT_DIR = config["LOCAL_INPUT_DIR"]
    FILE_MAIN_SUFFIX = config['FILE_MAIN_SUFFIX']

    file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"
    file_full_name = f"{INPUT_PREFIX}{file_inner_time_str}.{FILE_MAIN_SUFFIX}"
    remote_avl_path = os.path.join(REMOTE_INPUT_DIR, file_full_name)
    local_avl_path = os.path.join(LOCAL_INPUT_DIR, file_full_name)
    while retry_times > 0:
        # 计算阻塞时间, 比如一直没拉取到9号的文件，那么到10号0点会自动进入阻塞
        now = datetime.now()
        if now < trigger_time:
            wait_seconds = (trigger_time - now).total_seconds()
            print(f"{now.strftime('%Y-%m-%d %H:%M:%S')} 早于 {trigger_time.strftime('%Y-%m-%d %H:%M:%S')}, "
                  f"sftp_get将休眠 {wait_seconds}秒")
            await asyncio.sleep(wait_seconds)

        print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
              f"sftp_get任务激活中...")

        # 如果本地不存在待处理文件，或待处理文件为空文件
        if not os.path.exists(local_avl_path) or os.path.getsize(local_avl_path) == 0:
            print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                  f"待处理文件未存在本地，尝试从远端拉取文件，远端文件路径: {remote_avl_path}")
            # 第一步，使用sftp拉取文件到本地
            try:
                ssh = paramiko.SSHClient()
                ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                ssh.connect(config['SFTP_HOSTNAME'],
                            config['SFTP_PORT'],
                            config['SFTP_USERNAME'],
                            config['SFTP_PASSWORD'])
                sftp = ssh.open_sftp()
                sftp.stat(remote_avl_path)  # 如果远端文件不存在，raise IOError, 跳过下面的get方法
                sftp.get(remote_avl_path, local_avl_path)  # get方法在远端文件不存在或下载失败时，会报错，但仍会在本地生成空文件
            except IOError as io_error:
                print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                      f"ERROR:: 连接失败或远端目标文件不存在 {io_error}", flush=True)
            except Exception as e:
                exc = traceback.format_exc()
                print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                      f"ERROR:: {e}\n" + exc, flush=True)
            finally:
                if 'sftp' in locals():
                    sftp.close()
                if 'ssh' in locals():
                    ssh.close()

        if not os.path.exists(local_avl_path) or os.path.getsize(local_avl_path) == 0:
            print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                  f"文件拉取失败，等待{interval_seconds}秒后重试...", flush=True)
            await asyncio.sleep(interval_seconds)

            retry_times -= 1
            continue

        # 如果本地存在待处理文件
        print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
              f"现本地存在待处理文件，本地文件路径: {local_avl_path}")

        break


async def sftp_put(config):
    try:
        trigger_time = config["trigger_time"]
        OUTPUT_PREFIX_CSV = config["OUTPUT_PREFIX_CSV"]
        LOCAL_OUTPUT_DIR = config["LOCAL_OUTPUT_DIR"]
        REMOTE_OUTPUT_DIR = config["REMOTE_OUTPUT_DIR"]
        file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(config['SFTP_HOSTNAME'],
                    config['SFTP_PORT'],
                    config['SFTP_USERNAME'],
                    config['SFTP_PASSWORD'])
        sftp = ssh.open_sftp()
        local_csv_output_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")
        remote_csv_output_path = os.path.join(REMOTE_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")

        if os.path.exists(local_csv_output_path):
            sftp.put(local_csv_output_path, remote_csv_output_path)
            print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                  f"传输 {local_csv_output_path} 完成")

    except Exception as e:
        exc = traceback.format_exc()
        print(f'ERROR:: {e}\n' + exc, flush=True)
    finally:
        if 'sftp' in locals():
            sftp.close()
        if 'ssh' in locals():
            ssh.close()

        gc.collect()


