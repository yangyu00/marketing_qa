"""轻量 .env 加载（仅标准库）。

规则：
- 默认读取 ``PROJECT_ROOT/.env``（项目根由 config/settings.py 唯一解析，非 cwd）；
  文件不存在时静默跳过。
- 路径唯一解析点 ``env_file_path()``：``MARKETING_QA_ENV_FILE`` 指定时优先，
  否则用 ``DEFAULT_ENV_PATH``。CLI 的 ``--env-file`` 只作用于当前 CLI 进程，
  不写回该环境键；容器常驻部署由 ``run.sh`` 注入 ``-e MARKETING_QA_ENV_FILE``，
  使 CLI 与 HEALTHCHECK 短命进程读到同一份路径。
- 支持 # 注释、空行、可选的 export 前缀、单/双引号包裹的值。
- 只补齐「当前进程尚未设置」的变量：真实环境变量始终优先。
- 日志只记录键名，不打印任何值。
"""

from __future__ import annotations

import os
from pathlib import Path

from .settings import PROJECT_ROOT

DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
ENV_FILE_ENV_KEY = "MARKETING_QA_ENV_FILE"


def env_file_path() -> Path:
    """与 CLI / HEALTHCHECK 共用的 .env 路径解析点。"""
    raw = (os.environ.get(ENV_FILE_ENV_KEY) or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_ENV_PATH


def parse_env_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    result: dict = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        result[key] = value
    return result


def apply_env_file(path: Path | None = None) -> list:
    """把 .env 中尚未设置的变量写入 os.environ，返回实际写入的键名列表。"""
    env_path = path or env_file_path()
    applied: list = []
    for key, value in parse_env_file(env_path).items():
        if key not in os.environ:
            os.environ[key] = value
            applied.append(key)
    return applied
