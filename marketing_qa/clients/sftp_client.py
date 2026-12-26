"""SFTP 客户端：所有同步 paramiko 调用集中在此，且全部带网络超时。

超时常量独立于环境变量，避免新增配置键；连接挂起不会吃满常驻批次的超期兜底。
异常分型是本模块的关键契约：

* ``SftpConnectionError``：认证 / 参数 / 信道类故障，轮询不会自愈，
  由流水线立即上抛（CLI 归为退出码 2）；
* ``RemoteNotReadyError``（IOError 子类）：远端输入尚未就绪、连接暂时不可用
  或传输中断，由 ``pipeline/fetch.py`` / ``pipeline/upload.py`` 按各自预算重试。

回传与本地原子写同口径：先 put 到带 PID + 序号的 ``.part``，取消检查通过后才
rename 成正式远端文件名；任何未完成 rename 的路径都在 finally 清理，
避免超时取消的残留线程留下半截文件被下游定长解析。
"""

from __future__ import annotations

import itertools
import os

# 同进程多次重试不得复用同一个 .part 名（否则上次中断的残留会被误覆盖）
_UPLOAD_ATTEMPTS = itertools.count()

CONNECT_TIMEOUT = 30
BANNER_TIMEOUT = 30
AUTH_TIMEOUT = 30
CHANNEL_TIMEOUT = 60
# 固定超时合计：批次预算的 IO 开销与 run.sh 的优雅停止下限均由本常量派生
SFTP_TIMEOUT_TOTAL = CONNECT_TIMEOUT + BANNER_TIMEOUT + AUTH_TIMEOUT + CHANNEL_TIMEOUT


class SftpConnectionError(RuntimeError):
    """SFTP 连接 / 认证 / 信道故障，属于配置或环境类错误。"""


class RemoteNotReadyError(IOError):
    """远端输入文件尚未就绪、连接暂时不可用或传输中断，可重试。"""


_AUTH_EXC_ATTRS = ("AuthenticationException", "BadHostKeyException")


def _classify_connect_error(exc: Exception, paramiko_module) -> Exception:
    """把 paramiko.connect 的异常映射到快速失败 / 可重试两类。"""
    auth_types = tuple(
        cls for cls in (getattr(paramiko_module, name, None) for name in _AUTH_EXC_ATTRS)
        if isinstance(cls, type) and issubclass(cls, BaseException)
    )
    if isinstance(exc, (ValueError, TypeError)) or (auth_types and isinstance(exc, auth_types)):
        return SftpConnectionError(f"SFTP 连接或认证失败: {exc}")
    return RemoteNotReadyError(f"SFTP 连接暂不可用（可重试）: {exc}")


def connect(config):
    import paramiko  # 惰性导入：离线测试不依赖 SSH 栈

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(
            config["SFTP_HOSTNAME"], config["SFTP_PORT"],
            config["SFTP_USERNAME"], config["SFTP_PASSWORD"],
            timeout=CONNECT_TIMEOUT,
            banner_timeout=BANNER_TIMEOUT,
            auth_timeout=AUTH_TIMEOUT,
        )
    except Exception as exc:
        ssh.close()
        raise _classify_connect_error(exc, paramiko) from exc
    return ssh


def _open_sftp(ssh):
    try:
        sftp = ssh.open_sftp()
        sftp.get_channel().settimeout(CHANNEL_TIMEOUT)
        return sftp
    except Exception as exc:
        raise SftpConnectionError(f"SFTP 信道打开失败: {exc}") from exc


def fetch(ssh, remote_path: str, part_path: str) -> None:
    """先确认远端文件存在，再下载到临时路径；未就绪时 raise RemoteNotReadyError。"""
    sftp = _open_sftp(ssh)
    try:
        try:
            sftp.stat(remote_path)
        except IOError as exc:
            raise RemoteNotReadyError(f"远端文件不可用 {remote_path}: {exc}") from exc
        try:
            sftp.get(remote_path, part_path)
        except IOError as exc:
            raise RemoteNotReadyError(f"远端文件下载中断 {remote_path}: {exc}") from exc
    finally:
        sftp.close()


def _safe_remove(sftp, part: str) -> None:
    """尽力清理远端半成品；连接已坏时不能掩盖原始异常。"""
    try:
        sftp.remove(part)
    except (IOError, OSError):
        pass


def upload(ssh, local_path: str, remote_path: str, cancel_check=None) -> bool:
    """原子回传；返回是否真的落了正式文件名。

    任何未完成 rename 的路径（put 中断、取消、rename 失败）都在 finally 里
    清理带 PID + 序号的 .part，避免远端残留被下游定长解析误读。
    """
    part = f"{remote_path}.{os.getpid()}.{next(_UPLOAD_ATTEMPTS)}.part"
    sftp = _open_sftp(ssh)
    renamed = False
    try:
        sftp.put(local_path, part)
        if cancel_check is not None and cancel_check():
            return False
        sftp.rename(part, remote_path)
        renamed = True
        return True
    finally:
        if not renamed:
            _safe_remove(sftp, part)
        sftp.close()
