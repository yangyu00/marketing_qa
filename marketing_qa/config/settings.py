"""集中配置：平台默认值、路径工厂与任务配置投影。

- ``Settings`` 及其两个子配置的字段默认值直接引用 ``config/defaults.py`` 的
  ``PLATFORM_SETTING_DEFAULTS``（唯一事实源，不含任何业务线专属值）；
  命名、调度、轮询、身份标识等业务差异由 ``profiles/marketing/`` 的
  ``SETTING_DEFAULTS`` 差异补丁给出，``from_env()`` 逐层合并。
- **业务线契约键不可被环境变量覆盖**：命名/调度/轮询类键一旦允许同名覆盖，
  部署人员一个值就会抹平差异补丁，且清理正则、下游定长解析都会随之漂移。
  契约键 = ``_PROFILE_RESERVED_FIELDS`` ∪ 差异补丁声明的键，env 中出现即报配置错；
  只有平台级键（凭据、并发、保留期、可观测性、两个本地目录等）接受同名覆盖。
- ``_SETTINGS_FIELDS`` / ``_MODEL_FIELDS`` / ``_SFTP_FIELDS`` 只声明键名与类型，
  默认值由 ``dataclasses.fields()`` 派生。
- 项目根由 ``_resolve_project_root()`` 唯一解析：显式 ``MQ_PROJECT_ROOT`` >
  含 ``pyproject.toml`` 的包根 > cwd；模块导入时求值，早于 ``apply_env_file()``，
  故 ``MQ_PROJECT_ROOT`` 只能来自进程环境变量。
- ``transport_config()`` 是流水线任务唯一的运行时配置来源，含已解析好的全部路径
  与客户端回落分支所需的所有键（如 ``MODEL_CONCURRENCY``）。
"""

from __future__ import annotations

import dataclasses
import logging
import os
from dataclasses import MISSING, dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Optional

from marketing_qa.profiles import DEFAULT_PROFILE, PROFILE_NAMES, get_profile

from .defaults import PLATFORM_SETTING_DEFAULTS

# config/settings.py → config/ → marketing_qa/ → 项目根（pyproject.toml 所在层）
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent


def _resolve_project_root() -> Path:
    """项目根唯一解析点：显式 MQ_PROJECT_ROOT > 含 pyproject.toml 的包根 > cwd。

    包根优先于 cwd：从外部目录启动或安装到 site-packages 后，.env / inbox /
    output 仍落在同一份项目布局里；仅当源码不在标准布局时才回落 cwd。
    MQ_PROJECT_ROOT 在模块导入时求值，早于 apply_env_file()，仍只能来自进程环境。
    """
    raw = (os.environ.get("MQ_PROJECT_ROOT") or "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    if (_PACKAGE_ROOT / "pyproject.toml").is_file():
        return _PACKAGE_ROOT
    return Path.cwd()


PROJECT_ROOT = _resolve_project_root()


def resolve_local_dir(env: Mapping[str, str], key: str,
                      base: Path | None = None) -> Path:
    """平台级本地目录唯一解析点：绝对路径直用，相对路径按项目根拼接。

    写入侧（Settings.from_env）与可观测侧（runtime.status.configured_status_dirs）
    共用本函数，不再各写一份拼接规则；显式 base 用于自检/告警脚本指定临时根目录。
    """
    root = base if base is not None else PROJECT_ROOT
    fallback = root / ("inbox" if key == "MQ_LOCAL_INPUT_DIR" else "output")
    raw = (env.get(key) or "").strip()
    if not raw:
        return fallback
    path = Path(raw)
    return path if path.is_absolute() else root / path

logger = logging.getLogger(__name__)


class ConfigurationError(RuntimeError):
    """必需配置缺失或非法。"""


@dataclass(frozen=True)
class SftpSettings:
    host: str = ""
    port: int = PLATFORM_SETTING_DEFAULTS["sftp_port"]
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class ModelSettings:
    base_url: str = ""
    name: str = ""
    api_key: str = ""
    temperature: float = PLATFORM_SETTING_DEFAULTS["model_temperature"]
    timeout_seconds: float = PLATFORM_SETTING_DEFAULTS["model_timeout_seconds"]
    max_retries: int = PLATFORM_SETTING_DEFAULTS["model_max_retries"]


@dataclass(frozen=True)
class Settings:
    # 业务线：marketing（营销策略质检）；业务差异由 profile 预设给出
    profile: str = DEFAULT_PROFILE
    input_suffix: str = PLATFORM_SETTING_DEFAULTS["input_suffix"]      # 空 = 回落 file_main_suffix
    output_suffix: str = PLATFORM_SETTING_DEFAULTS["output_suffix"]     # 空 = 回落 file_main_suffix

    # 裸值只是平台中性兜底；from_env() 合并「平台公共默认 → 业务差异补丁 → 平台级覆盖」
    update_hour: int = 0
    update_minute: int = 0
    update_second: int = PLATFORM_SETTING_DEFAULTS["update_second"]
    update_day_of_month: Optional[int] = PLATFORM_SETTING_DEFAULTS["update_day_of_month"]
    delay_second: int = PLATFORM_SETTING_DEFAULTS["delay_second"]

    type_ids: frozenset = frozenset()
    batch_size: int = PLATFORM_SETTING_DEFAULTS["batch_size"]

    # 文件命名契约（下游按位置解析，勿随意修改）
    input_prefix: str = ""
    output_prefix_csv: str = ""
    file_main_suffix: str = PLATFORM_SETTING_DEFAULTS["file_main_suffix"]
    local_input_dir: Path = PROJECT_ROOT / "inbox"
    local_output_dir: Path = PROJECT_ROOT / "output"
    remote_input_dir: str = ""
    remote_output_dir: str = ""
    interval_seconds: int = PLATFORM_SETTING_DEFAULTS["interval_seconds"]
    retry_times: int = PLATFORM_SETTING_DEFAULTS["retry_times"]

    # 回传侧独立的重试预算（与取数预算解耦）
    upload_retry_times: int = PLATFORM_SETTING_DEFAULTS["upload_retry_times"]
    upload_interval_seconds: int = PLATFORM_SETTING_DEFAULTS["upload_interval_seconds"]

    # 模型侧并发上限：与分块行数解耦
    model_concurrency: int = PLATFORM_SETTING_DEFAULTS["model_concurrency"]

    # 启动时检测「最近窗口已过触发时刻但产物缺失」并立即补跑一次（日/月线通用）
    catch_up_on_start: bool = PLATFORM_SETTING_DEFAULTS["catch_up_on_start"]

    # 保留期清理
    retention_days: int = PLATFORM_SETTING_DEFAULTS["retention_days"]
    retention_dry_run: bool = PLATFORM_SETTING_DEFAULTS["retention_dry_run"]

    # 故障保护与错误行重分析
    max_empty_qa_ratio: float = PLATFORM_SETTING_DEFAULTS["max_empty_qa_ratio"]
    retry_rounds: int = PLATFORM_SETTING_DEFAULTS["retry_rounds"]
    retry_interval_seconds: int = PLATFORM_SETTING_DEFAULTS["retry_interval_seconds"]

    # 批次状态心跳 / 健康检查陈旧阈值 / 取消后释放锁前的收尾窗口
    status_heartbeat_seconds: int = PLATFORM_SETTING_DEFAULTS["status_heartbeat_seconds"]
    status_stale_seconds: int = PLATFORM_SETTING_DEFAULTS["status_stale_seconds"]
    cancel_grace_seconds: int = PLATFORM_SETTING_DEFAULTS["cancel_grace_seconds"]

    sftp: SftpSettings = field(default_factory=SftpSettings)
    model: ModelSettings = field(default_factory=ModelSettings)

    # ---- 路径与文件名工厂 ----
    def profile_obj(self):
        """当前业务线的静态描述（不含 IO，由 config 层下发给任务侧）。"""
        return get_profile(self.profile)

    def effective_suffix(self, kind: str) -> str:
        """输入 / 输出实际后缀；未单独配置时回落到 MQ_FILE_MAIN_SUFFIX。"""
        own = self.input_suffix if kind == "input" else self.output_suffix
        return own or self.file_main_suffix

    def inner_time_str(self, trigger_time: datetime) -> str:
        """按当前业务线契约生成文件名内的 14 位时间戳。"""
        return self.profile_obj().file_inner_time_str(trigger_time)

    def input_filename(self, trigger_time: datetime) -> str:
        return f"{self.input_prefix}{self.inner_time_str(trigger_time)}.{self.effective_suffix('input')}"

    def output_filename(self, trigger_time: datetime) -> str:
        return f"{self.output_prefix_csv}{self.inner_time_str(trigger_time)}.{self.effective_suffix('output')}"

    def error_filename(self, trigger_time: datetime) -> str:
        stem = f"{self.output_prefix_csv}{self.inner_time_str(trigger_time)}"
        return f"{stem}_ERROR.{self.effective_suffix('output')}"

    def skip_filename(self, trigger_time: datetime) -> str:
        stem = f"{self.output_prefix_csv}{self.inner_time_str(trigger_time)}"
        return f"{stem}_SKIP.{self.effective_suffix('output')}"

    def error_bak_filename(self, trigger_time: datetime) -> str:
        """重分析轮转用的临时明细名（收尾即 rename 成 ERROR 名）。"""
        stem = f"{self.output_prefix_csv}{self.inner_time_str(trigger_time)}"
        return f"{stem}_ERROR_BAK.{self.effective_suffix('output')}"

    def input_path(self, trigger_time: datetime) -> Path:
        return self.local_input_dir / self.input_filename(trigger_time)

    def output_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.output_filename(trigger_time)

    def error_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.error_filename(trigger_time)

    def skip_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.skip_filename(trigger_time)

    def error_bak_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.error_bak_filename(trigger_time)

    def remote_input_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_input_dir.rstrip('/')}/{self.input_filename(trigger_time)}"

    def remote_output_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_output_dir.rstrip('/')}/{self.output_filename(trigger_time)}"

    def lock_path(self) -> Path:
        """本业务线批次的跨进程互斥锁文件（位于已忽略的 output/ 下）。"""
        return self.local_output_dir / f".batch.{self.profile}.lock"

    def ensure_directories(self) -> None:
        self.local_input_dir.mkdir(parents=True, exist_ok=True)
        self.local_output_dir.mkdir(parents=True, exist_ok=True)

    def transport_config(self, trigger_time: datetime) -> dict:
        """流水线任务的唯一运行时配置来源：仅含任务侧实际读取的键。"""
        profile = self.profile_obj()
        return {
            "trigger_time": trigger_time,
            "PROFILE": self.profile,
            "PROMPT_REGISTRY": profile.prompt_registry,
            "PROMPT_KEY": profile.prompt_key,
            "TYPE_IDS": sorted(self.type_ids),
            "BATCH_SIZE": self.batch_size,
            "RETRY_ROUNDS": self.retry_rounds,
            "RETRY_INTERVAL_SECONDS": self.retry_interval_seconds,
            "INTERVAL_SECONDS": self.interval_seconds,
            "RETRY_TIMES": self.retry_times,
            "UPLOAD_RETRY_TIMES": self.upload_retry_times,
            "UPLOAD_INTERVAL_SECONDS": self.upload_interval_seconds,
            "INPUT_COLUMN_COUNT": profile.input_column_count,
            "OUTPUT_COLUMN_COUNT": profile.output_column_count,
            "INPUT_PATH": str(self.input_path(trigger_time)),
            "OUTPUT_PATH": str(self.output_path(trigger_time)),
            "ERROR_PATH": str(self.error_path(trigger_time)),
            "ERROR_BAK_PATH": str(self.error_bak_path(trigger_time)),
            "SKIP_PATH": str(self.skip_path(trigger_time)),
            "REMOTE_INPUT_PATH": self.remote_input_path(trigger_time),
            "REMOTE_OUTPUT_PATH": self.remote_output_path(trigger_time),
            "SFTP_HOSTNAME": self.sftp.host,
            "SFTP_PORT": self.sftp.port,
            "SFTP_USERNAME": self.sftp.username,
            "SFTP_PASSWORD": self.sftp.password,
            "BASE_URL": self.model.base_url,
            "MODEL_NAME": self.model.name,
            "MODEL_KEY": self.model.api_key,
            "MODEL_TEMPERATURE": self.model.temperature,
            "MODEL_TIMEOUT_SECONDS": self.model.timeout_seconds,
            "MODEL_MAX_RETRIES": self.model.max_retries,
            "MODEL_CONCURRENCY": self.model_concurrency,
            "MAX_EMPTY_QA_RATIO": self.max_empty_qa_ratio,
        }

    def trigger_time(self, now: datetime) -> datetime:
        """当天调度时刻 + 延时秒数。"""
        return datetime(
            now.year, now.month, now.day,
            self.update_hour, self.update_minute, self.update_second,
        ) + timedelta(seconds=self.delay_second)

    def schedule_cycle_seconds(self) -> int:
        """两次唤起之间的保守间隔，供常驻批次的超期兜底使用。"""
        return 24 * 3600 * (28 if self.update_day_of_month is not None else 1)

    # ---- 构造与校验 ----
    @classmethod
    def default(cls) -> "Settings":
        """与生产同一条构造路径的默认实例（供测试与自检使用）。"""
        return cls.from_env({})

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None,
                 profile: Optional[str] = None,
                 project_root: Optional[Path] = None) -> "Settings":
        """构造单条业务线的配置实例。

        合并顺序：平台公共默认 → 业务线差异补丁 → 平台级同名环境变量覆盖。
        契约键由差异补丁或平台公共默认定死，``reject_contract_overrides()``
        会拒绝 env 中的同名键。凭据等平台级配置始终来自同一份 env。
        """
        e = env if env is not None else os.environ
        # 业务线由 resolve_profiles() 决定并显式下传，不设单数 MQ_PROFILE 回落，
        # 避免与复数的 MQ_PROFILES 启用集合产生两套口径。
        profile_name = (profile or "").strip() or _SETTINGS_DEFAULTS["profile"]
        try:
            profile_obj = get_profile(profile_name)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc
        reject_contract_overrides(e, profiles=(profile_name,))
        defaults = {**_SETTINGS_DEFAULTS, **PLATFORM_SETTING_DEFAULTS,
                    **profile_obj.setting_defaults}
        contract = contract_fields((profile_name,))

        def resolve(spec, fallback, prefix=""):
            value = defaults.get(f"{prefix}{spec.attr}", fallback) if prefix else defaults[spec.attr]
            return value if spec.attr in contract else _read_env(e, spec, value)

        values = {spec.attr: resolve(spec, defaults[spec.attr])
                  for spec in _SETTINGS_FIELDS if spec.attr != "profile"}
        model_values = {
            spec.attr: resolve(spec, _MODEL_DEFAULTS[spec.attr], prefix="model_")
            for spec in _MODEL_FIELDS
        }
        sftp_values = {
            spec.attr: resolve(spec, _SFTP_DEFAULTS[spec.attr], prefix="sftp_")
            for spec in _SFTP_FIELDS
        }
        values["profile"] = profile_name

        # 以下四项不走 _EnvSpec 声明表；契约键取合并值，两个本地目录属平台级键
        values["type_ids"] = defaults["type_ids"]
        values["local_input_dir"] = resolve_local_dir(
            e, "MQ_LOCAL_INPUT_DIR", base=project_root)
        values["local_output_dir"] = resolve_local_dir(
            e, "MQ_LOCAL_OUTPUT_DIR", base=project_root)
        values["update_day_of_month"] = defaults["update_day_of_month"]

        values["sftp"] = SftpSettings(**sftp_values)
        values["model"] = ModelSettings(**model_values)
        return cls(**values)

    def validate(self, strict: bool = True) -> None:
        """strict=False 用于 --cleanup-only / --check；凭据缺失时不会静默启动。"""
        if self.profile not in PROFILE_NAMES:
            raise ConfigurationError(
                f"未知业务线 {self.profile!r}，可选：{', '.join(PROFILE_NAMES)}")
        if strict:
            required = {
                "MQ_SFTP_HOST": self.sftp.host,
                "MQ_SFTP_USER": self.sftp.username,
                "MQ_SFTP_PASSWORD": self.sftp.password,
                "MQ_MODEL_BASE_URL": self.model.base_url,
                "MQ_MODEL_NAME": self.model.name,
                "MQ_MODEL_KEY": self.model.api_key,
            }
            missing = sorted(name for name, value in required.items() if not value)
            if missing:
                raise ConfigurationError("缺少必需环境变量：" + ", ".join(missing))
        if not 0 <= self.update_hour <= 23:
            raise ConfigurationError("MQ_UPDATE_HOUR 必须在 0~23 之间")
        if not 0 <= self.update_minute <= 59 or not 0 <= self.update_second <= 59:
            raise ConfigurationError("MQ_UPDATE_MINUTE / MQ_UPDATE_SECOND 必须在 0~59 之间")
        if self.update_day_of_month is not None and not 1 <= self.update_day_of_month <= 31:
            raise ConfigurationError("MQ_UPDATE_DAY_OF_MONTH 必须在 1~31 之间")
        if self.delay_second < 0:
            raise ConfigurationError("MQ_DELAY_SECOND 不能为负")
        if self.batch_size < 1:
            raise ConfigurationError("MQ_BATCH_SIZE 必须大于等于 1")
        if not self.type_ids:
            raise ConfigurationError(
                "业务线契约 MQ_TYPE_IDS 不能为空（请在 profiles/marketing/__init__.py "
                "的 SETTING_DEFAULTS 中修正，不接受同名环境变量覆盖）")
        if self.interval_seconds <= 0:
            raise ConfigurationError("MQ_INTERVAL_SECONDS 必须大于 0")
        if self.retry_times < 0:
            raise ConfigurationError("MQ_RETRY_TIMES 不能为负")
        if self.upload_retry_times < 1:
            raise ConfigurationError("MQ_UPLOAD_RETRY_TIMES 必须大于等于 1")
        if self.upload_interval_seconds <= 0:
            raise ConfigurationError("MQ_UPLOAD_INTERVAL_SECONDS 必须大于 0")
        if self.model_concurrency < 1:
            raise ConfigurationError("MQ_MODEL_CONCURRENCY 必须大于等于 1")
        if self.retention_days < 1:
            raise ConfigurationError("MQ_RETENTION_DAYS 必须大于等于 1")
        if self.model.timeout_seconds <= 0:
            raise ConfigurationError("MQ_MODEL_TIMEOUT_SECONDS 必须大于 0")
        if self.model.max_retries < 0:
            raise ConfigurationError("MQ_MODEL_MAX_RETRIES 不能为负")
        if not 1 <= self.sftp.port <= 65535:
            raise ConfigurationError("MQ_SFTP_PORT 必须在 1~65535 之间")
        if not self.input_prefix or not self.output_prefix_csv:
            raise ConfigurationError("MQ_INPUT_PREFIX / MQ_OUTPUT_PREFIX_CSV 不能为空")
        if not self.effective_suffix("input") or not self.effective_suffix("output"):
            raise ConfigurationError(
                "MQ_FILE_MAIN_SUFFIX / MQ_INPUT_SUFFIX / MQ_OUTPUT_SUFFIX 解析后不能为空")
        if not 0 <= self.max_empty_qa_ratio <= 1:
            raise ConfigurationError("MQ_MAX_EMPTY_QA_RATIO 必须在 0~1 之间")
        if self.retry_rounds < 0:
            raise ConfigurationError("MQ_RETRY_ROUNDS 不能为负")
        if self.retry_interval_seconds < 0:
            raise ConfigurationError("MQ_RETRY_INTERVAL_SECONDS 不能为负")
        if self.status_heartbeat_seconds <= 0:
            raise ConfigurationError("MQ_STATUS_HEARTBEAT_SECONDS 必须大于 0")
        if self.status_stale_seconds <= self.status_heartbeat_seconds:
            raise ConfigurationError(
                "MQ_STATUS_STALE_SECONDS 必须大于 MQ_STATUS_HEARTBEAT_SECONDS")
        if self.cancel_grace_seconds < 0:
            raise ConfigurationError("MQ_CANCEL_GRACE_SECONDS 不能为负")


# ---- 环境变量声明表：只声明键名与类型，默认值从 dataclass 派生 ----
@dataclass(frozen=True)
class _EnvSpec:
    attr: str
    key: str
    kind: str = "str"        # str | int | float | bool


_SETTINGS_FIELDS = (
    _EnvSpec("input_suffix", "MQ_INPUT_SUFFIX"),
    _EnvSpec("output_suffix", "MQ_OUTPUT_SUFFIX"),
    _EnvSpec("update_hour", "MQ_UPDATE_HOUR", "int"),
    _EnvSpec("update_minute", "MQ_UPDATE_MINUTE", "int"),
    _EnvSpec("update_second", "MQ_UPDATE_SECOND", "int"),
    _EnvSpec("delay_second", "MQ_DELAY_SECOND", "int"),
    _EnvSpec("batch_size", "MQ_BATCH_SIZE", "int"),
    _EnvSpec("input_prefix", "MQ_INPUT_PREFIX"),
    _EnvSpec("output_prefix_csv", "MQ_OUTPUT_PREFIX_CSV"),
    _EnvSpec("file_main_suffix", "MQ_FILE_MAIN_SUFFIX"),
    _EnvSpec("remote_input_dir", "MQ_REMOTE_INPUT_DIR"),
    _EnvSpec("remote_output_dir", "MQ_REMOTE_OUTPUT_DIR"),
    _EnvSpec("interval_seconds", "MQ_INTERVAL_SECONDS", "int"),
    _EnvSpec("retry_times", "MQ_RETRY_TIMES", "int"),
    _EnvSpec("upload_retry_times", "MQ_UPLOAD_RETRY_TIMES", "int"),
    _EnvSpec("upload_interval_seconds", "MQ_UPLOAD_INTERVAL_SECONDS", "int"),
    _EnvSpec("model_concurrency", "MQ_MODEL_CONCURRENCY", "int"),
    _EnvSpec("catch_up_on_start", "MQ_CATCH_UP_ON_START", "bool"),
    _EnvSpec("retention_days", "MQ_RETENTION_DAYS", "int"),
    _EnvSpec("retention_dry_run", "MQ_RETENTION_DRY_RUN", "bool"),
    _EnvSpec("max_empty_qa_ratio", "MQ_MAX_EMPTY_QA_RATIO", "float"),
    _EnvSpec("retry_rounds", "MQ_RETRY_ROUNDS", "int"),
    _EnvSpec("retry_interval_seconds", "MQ_RETRY_INTERVAL_SECONDS", "int"),
    _EnvSpec("status_heartbeat_seconds", "MQ_STATUS_HEARTBEAT_SECONDS", "int"),
    _EnvSpec("status_stale_seconds", "MQ_STATUS_STALE_SECONDS", "int"),
    _EnvSpec("cancel_grace_seconds", "MQ_CANCEL_GRACE_SECONDS", "int"),
)

_MODEL_FIELDS = (
    _EnvSpec("base_url", "MQ_MODEL_BASE_URL"),
    _EnvSpec("name", "MQ_MODEL_NAME"),
    _EnvSpec("api_key", "MQ_MODEL_KEY"),
    _EnvSpec("temperature", "MQ_MODEL_TEMPERATURE", "float"),
    _EnvSpec("timeout_seconds", "MQ_MODEL_TIMEOUT_SECONDS", "float"),
    _EnvSpec("max_retries", "MQ_MODEL_MAX_RETRIES", "int"),
)

_SFTP_FIELDS = (
    _EnvSpec("host", "MQ_SFTP_HOST"),
    _EnvSpec("port", "MQ_SFTP_PORT", "int"),
    _EnvSpec("username", "MQ_SFTP_USER"),
    _EnvSpec("password", "MQ_SFTP_PASSWORD"),
)


# ---- 业务线契约键：不允许被同名环境变量覆盖 ----
_PROFILE_RESERVED_FIELDS = frozenset({
    "update_hour", "update_minute", "update_second", "update_day_of_month",
    "delay_second", "input_prefix", "output_prefix_csv", "file_main_suffix",
    "input_suffix", "output_suffix", "type_ids", "remote_input_dir",
    "remote_output_dir", "interval_seconds", "retry_times",
})

_EXTRA_ENV_KEYS = {
    "type_ids": "MQ_TYPE_IDS",
    "update_day_of_month": "MQ_UPDATE_DAY_OF_MONTH",
}

_KEY_BY_ATTR = {spec.attr: spec.key for spec in _SETTINGS_FIELDS}
_KEY_BY_ATTR.update({f"sftp_{spec.attr}": spec.key for spec in _SFTP_FIELDS})
_KEY_BY_ATTR.update({f"model_{spec.attr}": spec.key for spec in _MODEL_FIELDS})
_KEY_BY_ATTR.update(_EXTRA_ENV_KEYS)


@lru_cache(maxsize=None)
def contract_fields(profiles: tuple[str, ...] | None = None) -> frozenset:
    """业务线契约键集合（供 from_env、覆盖拒绝校验与文档自检复用）。

    profiles=None 表示全部注册业务线（文档自检口径）；传入启用集合时只合并这些
    线的差异补丁，避免新增业务线的补丁键被提升为所有线共同的契约键。
    """
    keys = set(_PROFILE_RESERVED_FIELDS)
    for name in (PROFILE_NAMES if profiles is None else profiles):
        keys.update(get_profile(name).setting_defaults)
    return frozenset(keys)


def reject_contract_overrides(env: Mapping[str, str],
                             profiles=None) -> None:
    """契约键出现在 env 中即报配置错，不静默忽略；只按启用业务线判定。"""
    names = tuple(resolve_profiles(env)) if profiles is None else tuple(profiles)
    contract = contract_fields(names)
    illegal = sorted(key for attr, key in _KEY_BY_ATTR.items()
                     if attr in contract and (env.get(key) or "").strip())
    if illegal:
        raise ConfigurationError(
            "业务线契约键不允许通过环境变量覆盖（请在 "
            "marketing_qa/profiles/marketing/__init__.py 的 SETTING_DEFAULTS 中修改，"
            "或改 config/defaults.py 的平台公共默认）：" + ", ".join(illegal))


def _field_defaults(cls) -> dict:
    """返回 dataclass 字段名到字段默认值的映射。"""
    result = {}
    for f in dataclasses.fields(cls):
        if f.default is not MISSING:
            result[f.name] = f.default
        elif f.default_factory is not MISSING:
            result[f.name] = f.default_factory()
    return result


_SETTINGS_DEFAULTS = _field_defaults(Settings)
_MODEL_DEFAULTS = _field_defaults(ModelSettings)
_SFTP_DEFAULTS = _field_defaults(SftpSettings)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_BOOL_VALUES = _TRUE_VALUES | _FALSE_VALUES


def resolve_profiles(env: Optional[Mapping[str, str]] = None) -> tuple[str, ...]:
    """解析常驻模式启用的业务线集合，默认全部注册业务线。

    ``MQ_PROFILES`` 逗号分隔，用于维护期临时停用某条业务线；未设置或为空时
    返回 ``PROFILE_NAMES`` 全集。未知名字直接报配置错，不静默忽略。
    """
    e = env if env is not None else os.environ
    raw = (e.get("MQ_PROFILES") or "").strip()
    if not raw:
        return PROFILE_NAMES
    names = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    if not names:
        raise ConfigurationError("MQ_PROFILES 不能为空")
    unknown = [name for name in names if name not in PROFILE_NAMES]
    if unknown:
        raise ConfigurationError(
            f"MQ_PROFILES 含未知业务线: {', '.join(unknown)}；可选：{', '.join(PROFILE_NAMES)}")
    return names


def _read_env(env: Mapping[str, str], spec: _EnvSpec, default: object) -> object:
    raw = env.get(spec.key)
    if raw is None or raw == "":
        return default
    if spec.kind == "str":
        return raw
    if spec.kind == "int":
        return int(raw)
    if spec.kind == "float":
        return float(raw)
    if spec.kind == "bool":
        value = raw.strip().lower()
        if value not in _BOOL_VALUES:
            raise ConfigurationError(
                f"{spec.key} 非法布尔值 {raw!r}，可选："
                f"{', '.join(sorted(_BOOL_VALUES))}")
        return value in _TRUE_VALUES
    raise ConfigurationError(f"未知的环境变量类型: {spec.kind}")
