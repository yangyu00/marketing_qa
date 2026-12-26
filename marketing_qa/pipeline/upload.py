"""阶段 4：校验结果文件存在且非空后原子回传。

与取数侧对称：认证 / 信道类故障快速失败，连接暂不可用与传输中断按
``UPLOAD_RETRY_TIMES`` / ``UPLOAD_INTERVAL_SECONDS`` 预算重试。
批次已取消（``cancel_event`` 置位）不重试、不落正式远端名。
"""

from __future__ import annotations

import asyncio
import logging
import os

from marketing_qa.clients import sftp_client
from marketing_qa.common.atomic_io import is_cancelled

logger = logging.getLogger(__name__)


class SftpUploadError(RuntimeError):
    """本地结果文件缺失或回传失败。"""


def _upload_once(config, local_path: str, remote_path: str) -> bool:
    """返回是否真的完成回传；批次已取消时不得被上层记为成功。"""
    if is_cancelled(config):
        return False
    ssh = sftp_client.connect(config)
    try:
        return sftp_client.upload(
            ssh, local_path, remote_path,
            cancel_check=lambda: is_cancelled(config),
        )
    finally:
        ssh.close()


async def sftp_put(config):
    local_path = config["OUTPUT_PATH"]
    remote_path = config["REMOTE_OUTPUT_PATH"]

    if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
        raise SftpUploadError(f"本地结果文件不存在或为空，拒绝回传: {local_path}")

    retries = int(config["UPLOAD_RETRY_TIMES"])
    interval = float(config["UPLOAD_INTERVAL_SECONDS"])
    last_error: Exception | None = None

    for attempt in range(1, retries + 1):
        if is_cancelled(config):
            raise SftpUploadError("批次已取消，未执行正式回传")
        try:
            uploaded = await asyncio.to_thread(_upload_once, config, local_path, remote_path)
        except sftp_client.SftpConnectionError as exc:
            raise SftpUploadError(f"SFTP 认证/信道类故障，回传无法自愈: {exc}") from exc
        except IOError as exc:
            last_error = exc
            logger.warning("SFTP 回传暂不可用（第 %d/%d 次）: %s", attempt, retries, exc)
        except Exception as exc:
            raise SftpUploadError(f"SFTP 回传失败: {exc}") from exc
        else:
            if uploaded:
                logger.info("传输 %s 完成", local_path)
                return
            raise SftpUploadError("批次已取消，未执行正式回传")

        if attempt < retries:
            await asyncio.sleep(interval)

    raise SftpUploadError(
        f"SFTP 回传在 {retries} 次重试后仍失败: {last_error}")
