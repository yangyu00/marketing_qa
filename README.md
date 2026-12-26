# marketing_qa · 营销策略质检批处理平台（工程化 1.0.0）

营业厅通话文本的营销策略质检批处理服务。原项目是「古法编程」脚本集：配置散落在
`config.py` 的多个字典里、提示词靠 `pkgutil` + `abs_import` 动态加载、任务函数吞异常、
SFTP 与模型 IO 直接写在任务里、无原子写 / 无锁 / 无状态 / 无测试 / 无容器规范。
本版本参考 `ai_comment` 仓库的分层与契约口径完成工程化重构，**业务语义与提示词文案
逐字保持不变**。

一句话链路：每日 01:05 唤起、+300s 触发 → SFTP 拉取当天唯一 `F09243.AVL` → 按 38 列
定长 TSV 重组字段内换行 → 按第一列前 3 位选提示词包逐条调用大模型 → 宽松解析 JSON
写入 30 个结果列 → `WA0296.csv` 明细与 ERROR/SKIP 明细原子写出 → ERROR 明细有限轮重分析
→ 原子回传并清理过期产物。

架构与数据契约看本文；部署、容器运行与排障看 `how_to_run.txt`。

---

## 1. 工程化现状总览

| 项 | 现状 |
|---|---|
| 分层 | 平台层 `common / config / contract / prompts / pipeline / runtime / clients` 七层 + `profiles/marketing/` 业务线；`common` 提供共用原子 IO，`pipeline` 与 `runtime` 只向下依赖 |
| 业务线 | `profiles/marketing/` 持有提示词文案、38 列契约与差异补丁；注册表 `_PROFILE_BUILDERS` 保留扩展位，`config` 层不反向依赖 `profiles` |
| 配置 | dataclass 字段默认值直接引用 `config/defaults.py` 的 `PLATFORM_SETTING_DEFAULTS` 单源；业务差异由 `SETTING_DEFAULTS` 补丁给出；命名/调度等契约键不可被同名环境变量覆盖；无全局单例，实例由 `cli` 显式下传 |
| 项目根 | `MQ_PROJECT_ROOT` 显式指定优先，否则为模块导入时工作目录（`Path.cwd()`）；容器 `-w /app`，裸机在项目根运行 |
| 依赖 | `requirements.txt` 为唯一事实源，精确锁定 `aiohttp==3.13.5` / `paramiko==3.5.1`；TSV 读取只用标准库，`pyproject.toml` 动态读取依赖与版本；镜像只装依赖，源码由 `-v <项目根>:/app` 挂卷提供 |
| 数据契约 | `contract/` 只管空值口径、宽松 JSON 解析、质检输入输出基类与定长字段 TSV 读取；列数与结果列由 `profiles/marketing/columns.py` 及 `contract/qa_io.py` 声明 |
| 提示词 | 平台 `prompts/` 只留 `PromptPackage` / `PromptRegistry` 抽象；五套 `qa01/qa03/qa05/qa06/qa07` 文案冻结在 `profiles/marketing/text/`，注册与映射在 `packages.py` 静态完成，不再 `importlib.reload` |
| 原子性 | 输入 / 主产物 / ERROR / SKIP / ERROR_BAK 均用带 PID 的 `.part` 原子写，远端回传也用 `.part + rename`；并发实例不互覆盖，异常均清理半成品 |
| 客户端 | `clients/` 集中外部 IO；paramiko 连接/信道带超时且异常分型（认证/参数/信道类快速失败，DNS 抖动、超时、拒连、文件未就绪可重试），aiohttp 整批次复用会话，按 `MQ_MODEL_CONCURRENCY` 限流、分块级取一次 `output/` 下 token 文件的跨进程配额 |
| 调度 | `runtime/scheduler.py` 顺序调度；`cli.run_all_scheduled` 用 `asyncio.gather` 并行常驻全部启用业务线，每线由 `_supervise_profile` 单独监督；锁按业务线隔离 |
| 磁盘有界 | 启动前 / `--cleanup-only` 由 `retention.cleanup_many()` 一次扫描覆盖全部命名契约（含 `_ERROR` / `_SKIP` / `_ERROR_BAK`），常驻每次批次结束后由 `cleanup()` 按线隔离执行；活跃 `.part/.tmp` 有 1 小时保护 |
| 日志与退出码 | `runtime/logging_conf.py` 唯一格式定义处；0 成功、2 配置/连接错（沿 `BatchFailedError.cause` / `__cause__` 链判定）、3 运行失败（带 traceback）；常驻批次失败不退出进程，另由 `.batch.<线>.status` 暴露 |
| 回传重试 | `pipeline/upload.py` 与取数侧对称：认证/信道类快速失败，连接暂不可用与传输中断按 `MQ_UPLOAD_RETRY_TIMES` / `MQ_UPLOAD_INTERVAL_SECONDS` 重试；put 失败清理远端 `.part` |
| 故障保护 | 空质检结果占比超过 `MQ_MAX_EMPTY_QA_RATIO` 即判批次失败、不回传；ERROR 明细由 `pipeline/retry.py` 按 `MQ_RETRY_ROUNDS` 有限轮重分析 |
| 月度补跑 | 按月调度的业务线启动时检测「本窗口刚过触发时刻且本月产物缺失」立即补跑一次（`MQ_CATCH_UP_ON_START` 可关），不引入 last_run 状态机 |
| 测试 | `tests/` 全离线 unittest 回归套件，含注入假模型客户端的全链路回归、契约守卫、空闲心跳回归与文档/实现口径一致性自检 |

---

## 2. marketing 业务线做什么

输入是 **38 列定长 TSV（`.AVL`，无表头、无引号）**：前 7 列是基础字段
（质检类型 / 通话日期 / 用户号码 / 地市名称 / 通话流水号 / 坐席文本 / 客户文本），
后 31 列是扩展槽。字段内可能出现换行符，物理行数远多于逻辑记录数，由
`contract/avl_reader.py` 按 `num_fields=38` 重组（与旧实现在真实 AVL 的 2638 行上
逐行等价）。空值记号 `\N` / `NULL` / `null` 统一归一为空串，不做 pandas NA 推断。

| 输出列 | 内容 |
|---|---|
| 1–5 | `type_` / `time` / `product_no` / `city_name` / `flow_num`，原样透传 |
| 6–7 | 坐席与客户文本刻意置空，避免下游定长解析被对话文本里的换行/Tab 破坏 |
| 8 | `result_time`，质检完成时间 |
| 9–38 | `res_1` … `res_30`，由各提示词包的 `mirror_dict` 从模型 JSON 键映射而来 |

提示词包键 = 第一列前 3 位（与原 `str(row[1])[:3]` 等价），由
`profiles/marketing/__init__.py::prompt_key` 给出；注册中心覆盖 9 个类型：

| 包 | 类型 | 模型 JSON 键 → 结果列 | 输入扩展槽 |
|---|---|---|---|
| qa01 营销规范质检 | 101–105 | `res_i` → `res_{2i-1}`，`reason_i` → `res_{2i}` | `pending_qc_number` = 最后一列 |
| qa03 86 呼入推荐质检 | 201 | `得分` / `打分说明` → `res_1` / `res_2` | — |
| qa05 普席退费规范质检 | 401（含 `401-流量包` 等带业务后缀） | `质检1结果` … `业务名称` → `res_1`…`res_5` | `seat_text_2` / `user_text_2` / `business_definition` = 倒数 3/2/1 列 |
| qa06 流量争议要素质检 | 301 | `key_1`…`key_4` / `reasons` → `res_1`…`res_5` | `complaint_content` = 最后一列 |
| qa07 应派未派质检 | 302 | `判定结果` / `判定说明` → `res_1` / `res_2` | — |

`contract/json_payload.py` 提供宽松 JSON 解析（支持 `<think>` 块、` ```json ` 代码块、
全角引号/冒号、值内裸引号转义、JSON 后附带解释文字），解析失败降级为空结果，
由流水线按空结果比例判定是否属于模型服务故障，而不是在解析层吞掉异常。

### 处理流水线

`cli.run_pipeline()` 用 `SequentialTaskScheduler` 把四个异步任务串成一个批次，
任一任务失败即中止该批次并上抛 `BatchFailedError`：

| 顺序 | 任务 | 职责 |
|---|---|---|
| 1 | `pipeline/fetch.py::sftp_get` | 等待触发时间后，按 `MQ_INTERVAL_SECONDS` 间隔、`MQ_RETRY_TIMES` 次重试原子拉取远端输入；耗尽即抛 `SftpFetchError` |
| 2 | `pipeline/generate.py::generate_qa` | 分块读取、构造提示词、批次级复用模型会话并发调用、解析并原子写出主产物 / ERROR / SKIP |
| 3 | `pipeline/retry.py::retry_on_error` | 对 ERROR 明细做有限轮重分析，成功行原子追加主产物、剩余行原子写回 ERROR |
| 4 | `pipeline/upload.py::sftp_put` | 校验结果文件存在且非空后原子回传；失败即抛 `SftpUploadError` |

`--spec` 可只跑其中一步（1~4）。常驻模式下 `schedule_at` 每天在调度时刻唤起批次创建，
批次 `trigger_time` = 当天调度时刻 + `delay_second`；到达触发时间前的等待由 `sftp_get`
内部完成。所有同步 IO（paramiko、保留期清理）都走 `asyncio.to_thread`，不阻塞事件循环。

远端输入文件 `F09243{YYYYMMDD}000000.AVL` 由上游生成并放到 `MQ_REMOTE_INPUT_DIR`，
获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，
不提供生产取值。`sftp_get` 在轮询耗尽后抛 `SftpFetchError`，批次转 `BatchFailedError`；
常驻模式由 `_supervise_profile` 记录失败并只重启该业务线、不退出进程，`--once` 补跑以
退出码 3 结束。属外部依赖。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt # 依赖唯一事实源（精确锁定）；版本读 __version__
├── .env                            # 本交付包附带的实配（值来自原 config.py，见第 4 节）
├── .env.example                    # 唯一部署模板（占位值）
├── .env.full.example               # 全量可覆盖项参考清单（契约键一律注释化）
├── .gitignore / .dockerignore       # 忽略 .idea/、inbox/、output/、日志与 .part/.tmp
├── README.md / how_to_run.txt       # 架构与数据契约 / 容器运行与排障
├── Dockerfile / run.sh              # 运行时镜像 / 一键启动脚本
├── io_samples/marketing/            # 输入 / 输出对照样例（6 条记录，含字段内换行）
├── inbox/                           # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                          # 唯一输出目录（运行期生成，已忽略；含锁/状态/配额 token）
├── scripts/alert_status.py          # 状态文件告警脚本
├── tests/                           # 全离线 unittest 回归套件
└── marketing_qa/                    # 可安装 Python 包
    ├── __main__.py / cli.py         # 统一入口、参数解析、常驻与退出码
    ├── config/                      # defaults.py、settings.py、env.py
    ├── contract/                    # normalize / json_payload / qa_io / avl_reader
    ├── prompts/                     # base.py（PromptPackage）、registry.py
    ├── profiles/                    # 注册表 + marketing 业务线（text/ 五套冻结文案）
    ├── common/                      # atomic_io.py（共用原子写/下载/取消判定）
    ├── pipeline/                    # fetch / generate / retry / upload
    ├── runtime/                     # scheduler / retention / logging_conf / lock /
    │                                # status / healthcheck / model_quota
    └── clients/                     # model_client.py / sftp_client.py
```

依赖方向：`cli → profiles / pipeline / runtime → common / clients / contract / config`；
`common` 不反向引用任何上层；`config/settings.py` 从 `profiles` 取业务线注册表与差异
补丁，但平台公共默认在 `config/defaults.py`，`profiles` 不持有也不反向依赖 `config`；
外部 IO 只集中在 `clients/`，便于测试注入假客户端。

---

## 4. 配置

启动顺序固定为 `configure_logging → apply_env_file → resolve_profiles →
Settings.from_env(profile=...) → validate`。进程环境变量优先于 `.env`；`.env` 只在
启动时读一次，读取异常归退出码 2；日志只打印键名不打印值。`Settings` 实例由 `cli`
显式传给 `run()`，再由 `transport_config()` 投影成任务字典，任务侧不读环境变量、
不读全局单例。

`.env` 路径单源：`config/env.py::env_file_path()` 是唯一解析点（`MARKETING_QA_ENV_FILE`
优先，否则 `PROJECT_ROOT/.env`）。`--env-file` 只影响当前 CLI 进程，适合一次性自检 /
补跑；容器常驻部署用 `MARKETING_QA_ENV_FILE` 指定自定义路径，`run.sh` 会把它注入 `-e`，
使 HEALTHCHECK 短命进程与 CLI 读到同一份状态目录口径。

**`.env` 实配随本交付包附带**（键前缀为 `MQ_`，与参考仓库 `AC_` 口径一一对应）：
8 个生效键与 `.env.example` 完全同构，值取自原 `config.py` 的
`sftp_connect_config` 与 `llm_config`；`.dockerignore` 排除它，不进镜像；
`.env.example` 仍是唯一部署模板，`.env.full.example` 只用于查阅键口径，**不要整体
cp 成 `.env`**（契约键会触发拒绝）。

`Settings.from_env()` 先调 `reject_contract_overrides()`：env 中一旦出现业务线契约键
（如 `MQ_INPUT_PREFIX` / `MQ_UPDATE_HOUR`），立即抛 `ConfigurationError` 归退出码 2，
并指明应改 `profiles/marketing/__init__.py` 的 `SETTING_DEFAULTS`。契约键只认合并后的
差异补丁值，不接受同名覆盖；空串契约键不算显式覆盖。

默认值分层、各自单源：`config/defaults.py::PLATFORM_SETTING_DEFAULTS` 是平台公共默认
的唯一事实源；三个配置 dataclass 的字段默认值直接引用该表，`_SETTINGS_DEFAULTS` 等仍
由 `dataclasses.fields()` 派生。业务差异由 `SETTING_DEFAULTS` 差异补丁给出（只写与平台
公共默认不同的项，不整表复制）。`from_env()` 按「平台公共默认 → 业务差异补丁 →
平台级同名环境变量覆盖」合并，`_SETTINGS_FIELDS` 等声明表只声明键名与类型。
`Settings.default()` 走 `cls.from_env({})` 即生产同一构造路径；`Settings()` 只代表
未经差异补丁的裸实例，二者不同，由 `tests/test_config_sources.py` 分别断言。

### 必填凭据（6 项，缺失即退出码 2）

`MQ_SFTP_HOST` / `MQ_SFTP_USER` / `MQ_SFTP_PASSWORD`、
`MQ_MODEL_BASE_URL` / `MQ_MODEL_NAME` / `MQ_MODEL_KEY`。
6 项取值由部署环境提供（占位：`<SFTP 凭据责任人>` / `<模型 API 凭据责任人>`）；
`.env.example` 只给出同名占位键。缺失时 `Settings.validate()` 抛 `ConfigurationError`。
属外部依赖。

模型侧上游契约：`MQ_MODEL_BASE_URL` 需为 OpenAI 兼容 `/v1/chat/completions` 完整地址，
请求为 POST，头 `Authorization: Bearer ${MQ_MODEL_KEY}`，体含 `model = MQ_MODEL_NAME`、
`messages`（system / user 两条）、`temperature = MQ_MODEL_TEMPERATURE`；
`MQ_MODEL_TIMEOUT_SECONDS` 作为 `aiohttp.ClientTimeout(total=...)`，每个批次复用一个
`ClientSession`。响应文本取 `choices[0].message.content`；`KeyError` / `IndexError` /
`TypeError` / `ValueError` 记 ERROR 后降级为空串，超时与其它异常按
`MQ_MODEL_MAX_RETRIES` 退避重试（`min(2 ** (attempt - 1), 8)` 秒），耗尽记 ERROR 后
降级为空串。属外部依赖。`MQ_MODEL_MAX_RETRIES` 取 0 时仍至少发起 1 次请求。

### 配置键口径：平台级可覆盖 / 业务线契约

平台级键（无 `[契约]` 标注）：凭据、并发、保留期、故障保护、可观测性、两个本地目录等，
可按需写进 `.env` 覆盖。业务线契约键（标 `[契约]`）：命名、调度、身份标识、远端目录、
轮询等差异项由 `SETTING_DEFAULTS` 或 `config/defaults.py` 定死，不允许通过同名环境
变量覆盖；env 中出现即抛 `ConfigurationError` 归退出码 2。表中取值仅用于查阅本线预设。

| 分组 | 键 | 默认 | 说明 |
|---|---|---|---|
| 业务线 | `MQ_PROFILES` | marketing | 逗号分隔启用集合；未设置/留空 = 全部注册业务线 |
| 调度 | `MQ_UPDATE_HOUR` / `MQ_UPDATE_MINUTE` / `MQ_UPDATE_SECOND` | 1 / 5 / 0 | 每日唤起时刻 [契约] |
| 调度 | `MQ_UPDATE_DAY_OF_MONTH` | 空 | 空=每天；1–31=每月特定日 [契约] |
| 调度 | `MQ_DELAY_SECOND` | 300 | 批次触发时间 = 调度时刻 + 本值 [契约] |
| 业务 | `MQ_TYPE_IDS` | 9 个类型 | 允许处理的身份标识集合，由提示词包注册键派生 [契约] |
| 业务 | `MQ_BATCH_SIZE` | 5 | 模型并发分块行数 |
| 重分析 | `MQ_RETRY_ROUNDS` / `MQ_RETRY_INTERVAL_SECONDS` | 3 / 30 | ERROR 明细重分析轮数与轮前间隔 |
| 命名 | `MQ_INPUT_PREFIX` / `MQ_OUTPUT_PREFIX_CSV` / `MQ_FILE_MAIN_SUFFIX` | F09243 / WA0296 / csv | 下游按位置解析，勿随意改；清理规则自动跟随 [契约] |
| 命名 | `MQ_INPUT_SUFFIX` / `MQ_OUTPUT_SUFFIX` | AVL / 空 | 空=回落 `MQ_FILE_MAIN_SUFFIX` [契约] |
| 目录 | `MQ_LOCAL_INPUT_DIR` / `MQ_LOCAL_OUTPUT_DIR` | inbox / output | 相对路径按项目根解析；状态/锁/配额目录跟随 output |
| 目录 | `MQ_REMOTE_INPUT_DIR` / `MQ_REMOTE_OUTPUT_DIR` | `/ftpdata2/data_reverse/wangsi` | 远端取数 / 回传目录 [契约] |
| 取数 | `MQ_INTERVAL_SECONDS` / `MQ_RETRY_TIMES` | 600 / 120 | 轮询间隔与重试次数 [契约] |
| 回传 | `MQ_UPLOAD_RETRY_TIMES` / `MQ_UPLOAD_INTERVAL_SECONDS` | 3 / 60 | 回传侧重试次数与间隔；认证/信道类故障不重试 |
| 并发 | `MQ_MODEL_CONCURRENCY` | 5 | 每线配额，跨进程总闸取各线最大值（常驻+补跑共享 token） |
| 可观测 | `MQ_STATUS_HEARTBEAT_SECONDS` / `MQ_STATUS_STALE_SECONDS` | 60 / 300 | 批次/空闲心跳间隔 / 健康检查陈旧阈值；stale 必须大于心跳 |
| 取消收尾 | `MQ_CANCEL_GRACE_SECONDS` | 5 | 批次取消后、释放跨进程锁前给残留 IO 的收尾窗口 |
| 项目根 | `MQ_PROJECT_ROOT` | 启动时 cwd | 从别处启动或安装到 site-packages 后在进程环境变量中显式指定；写在 `.env` 里不生效 |
| 补跑 | `MQ_CATCH_UP_ON_START` | true | 月度业务线窗口刚过触发时刻且本月产物缺失时补跑一次 |
| 清理 | `MQ_RETENTION_DAYS` / `MQ_RETENTION_DRY_RUN` | 30 / false | 本地产物保留期与演练开关 |
| 故障保护 | `MQ_MAX_EMPTY_QA_RATIO` | 0.2 | 空结果占比超过该比例即判批次失败、不回传；0~1，设 1 可临时关闭 |
| SFTP | `MQ_SFTP_PORT` | 22 | 端口（出站对端端口，非监听端口） |
| 模型 | `MQ_MODEL_TEMPERATURE` / `MQ_MODEL_TIMEOUT_SECONDS` / `MQ_MODEL_MAX_RETRIES` | 0.5 / 120 / 3 | 请求参数与超时、退避重试次数 |

取值范围与缺失行为：`validate()` 逐项限定 `MQ_UPDATE_HOUR 0~23`、
`MQ_UPDATE_MINUTE / MQ_UPDATE_SECOND 0~59`、`MQ_UPDATE_DAY_OF_MONTH 空或 1~31`、
`MQ_DELAY_SECOND ≥ 0`、`MQ_BATCH_SIZE ≥ 1`、`MQ_INTERVAL_SECONDS > 0`、
`MQ_RETRY_TIMES ≥ 0`、`MQ_UPLOAD_RETRY_TIMES ≥ 1`、`MQ_UPLOAD_INTERVAL_SECONDS > 0`、
`MQ_MODEL_CONCURRENCY ≥ 1`、`MQ_RETENTION_DAYS ≥ 1`、`MQ_MODEL_TIMEOUT_SECONDS > 0`、
`MQ_MODEL_MAX_RETRIES ≥ 0`、`MQ_SFTP_PORT 1~65535`、`MQ_TYPE_IDS` 不能为空、
`MQ_MAX_EMPTY_QA_RATIO 0~1`、命名前缀与实际生效后缀不能为空（避免清理正则退化）、
`MQ_RETRY_ROUNDS ≥ 0`、`MQ_RETRY_INTERVAL_SECONDS ≥ 0`、
`MQ_STATUS_HEARTBEAT_SECONDS > 0`、`MQ_STATUS_STALE_SECONDS` 大于心跳间隔、
`MQ_CANCEL_GRACE_SECONDS ≥ 0`、`MQ_PROFILES` 只能含已注册业务线名；
越界抛 `ConfigurationError` 归退出码 2。除 6 项必填凭据外，平台级键为空或未设置时
回落到合并后的默认值；契约键不受 env 影响。`--cleanup-only` 与 `--check` 以
`strict=False` 校验，不要求外部凭据；`--check` 只打印配置摘要，不创建目录、
不做清理、不连外部服务。

SFTP 连接超时（连接 / banner / 认证 30s、信道 60s）是 `clients/sftp_client.py`
的固定常量，不占用新的环境变量。

### 业务线预设与启用集合

`profiles/marketing/__init__.py::SETTING_DEFAULTS` 给出与平台公共默认的差异：
`update_hour=1`、`update_minute=5`、`type_ids`（9 个）、`input_prefix=F09243`、
`output_prefix_csv=WA0296`、`input_suffix=AVL`、两个远端目录均为
`/ftpdata2/data_reverse/wangsi`。名字与惰性构造器统一登记在
`profiles/__init__.py::_PROFILE_BUILDERS`，`PROFILE_NAMES` 由注册表派生。

原 `config.py` 的逐项落位见 `.env` 末尾的「取值来源存档」注释：未被引用的
`mysql_config`、两套注释掉的备选 `llm_config` 已删除；`REQUEST_INTERVAL=2` 由
`MQ_MODEL_CONCURRENCY` 信号量限流替代；`ERROR_RETRIES=2`（原值未被使用）落到
`MQ_RETRY_ROUNDS=3`；`INTERVAL_DAY=0` 由按日文件名契约表达；本地目录
`avl_origin/` 统一为 `inbox/`。

---

## 5. 相对原项目的工程化改造

| 原项目问题 | 本版本做法 |
|---|---|
| `config.py` 里 5 个字典、凭据硬编码、注释掉的备选模型配置 | `config/defaults.py` + `SETTING_DEFAULTS` 差异补丁 + `.env` 三层单源，凭据只在 `.env` |
| `sys.path.append` / `abs_import` / `pkgutil` 动态导入 + `importlib.reload(prompts)` | `PromptPackage` / `PromptRegistry` 静态注册，文案与契约分文件 |
| pandas 读取造成 `nan`、数字串被推断、裸 `except:` 吞异常 | 标准库定长 TSV 重组 + 空值归一化，异常按类型分型上抛 |
| 任务函数直接 `print`、日志格式各异 | `logging_conf` 唯一格式定义，logger 分级 |
| `sftp.get` 直接写正式名，失败留下空文件被下游读取 | `.part` 原子下载 / 写出 / 回传 + rename，取消检查 |
| 无跨进程锁、无状态文件、常驻失败静默 | fcntl 锁按业务线隔离、`.batch.<线>.status` 心跳与连续失败计数、HEALTHCHECK |
| 模型请求每次新建 `ClientSession`、`request_delay*i` 错峰 | 批次级复用会话 + 信号量 + 跨进程 token 配额 |
| 重试 3 轮 / 30 秒硬编码，ERROR_BAK 直接 `os.rename` | `MQ_RETRY_ROUNDS` / `MQ_RETRY_INTERVAL_SECONDS` 配置化，全链路原子写 |
| 输出文件可能 0 字节也继续回传 | 结果行数 / 空结果比例校验，失败不落正式产物、不回传 |
| 无保留期、无容器规范、无测试 | retention 清理、Dockerfile + run.sh + HEALTHCHECK、全离线 unittest 套件 |

---

## 6. 测试与运行

```
python3 -m unittest discover -s tests -v     # 全离线回归，不连任何外部服务
python3 -m marketing_qa --check              # 配置自检，不创建目录 / 不连外部
python3 -m marketing_qa --once 2026-12-24 --profile marketing --spec 2
python3 -m marketing_qa --cleanup-only
./run.sh                                     # 后台常驻（详见 how_to_run.txt）
```
