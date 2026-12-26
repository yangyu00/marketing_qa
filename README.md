# marketing_qa · 营销策略质检批处理平台（工程化 1.0.0）

营业厅通话文本的营销策略质检批处理服务。

一句话链路：每日 01:05 唤起、+300s 触发 → SFTP 拉取当天唯一 `F09243.AVL` → 按 38 列
定长 TSV 重组字段内换行 → 按第一列前 3 位选提示词包逐条调用大模型 → 宽松解析 JSON
写入 30 个结果列 → `WA0296.csv` 明细与 ERROR/SKIP 明细原子写出 → ERROR 明细有限轮重分析
→ 原子回传并清理过期产物。

架构与数据契约看本文；部署、容器运行与排障看 `how_to_run.txt`。

---

## 1. 工程化现状总览

| 项 | 现状 |
|---|---|
| 分层 | 平台层 `common / config / contract / prompts / pipeline / runtime / clients` 七层 + `profiles/marketing/` 业务线；`common` 提供共用原子 IO 与墙上钟等待，`runtime/batch.py` 编排 `pipeline` 四阶段并承载统一批次链路，`pipeline` 不反向依赖 `runtime`，`common` 不反向引用任何上层 |
| 业务线 | 单业务线 `marketing`，不预留多业务线扩展；`profiles/marketing/` 持有提示词文案、38 列契约与差异补丁，`profiles/__init__.py` 在导入时构造唯一 `MARKETING_PROFILE`，`config/settings.py` 直接引用该静态描述，`profiles` 不反向依赖 `config` |
| 配置 | dataclass 字段默认值直接引用 `config/defaults.py` 的 `PLATFORM_SETTING_DEFAULTS` 单源；业务差异由 `SETTING_DEFAULTS` 补丁给出；命名/调度等契约键不可被同名环境变量覆盖；无全局单例，实例由 `cli` 显式下传 |
| 项目根 | `config/settings.py::_resolve_project_root()` 唯一解析点：`MQ_PROJECT_ROOT` > 含 `pyproject.toml` 的包根 > 同样含 `pyproject.toml` 的 cwd > 包根；`--check` 强校验 `pyproject.toml` / `run.sh` / `.env.example` / `marketing_qa` 包齐全，从外部目录或 site-packages 启动会明确报错而不是静默偏移到别的 `.env` / `output` |
| 依赖 | `requirements.txt` 为运行时依赖唯一事实源，精确锁定 `aiohttp==3.13.5` / `paramiko==3.5.1`；`pyproject.toml` 动态读取依赖与版本，并用 `[project.optional-dependencies].dev` 单独声明静态检查工具（`pip install -e '.[dev]'`）；TSV 读取只用标准库；镜像装依赖 + 一份 `marketing_qa/` 包副本（保证脱卷时 HEALTHCHECK 仍可运行），不含脚本/文档/样例/测试，运行期 `-v <项目根>:/app` 挂卷覆盖 `/app`，改代码无需重建镜像 |
| 数据契约 | `contract/` 只管空值口径、宽松 JSON 解析、质检输入输出基类与定长字段 TSV 读取；列数与结果列由 `contract/qa_io.py` 单源派生，`profiles/marketing/columns.py` 仅做业务线视角再导出 |
| 提示词 | 平台 `prompts/` 只留 `PromptPackage` / `PromptRegistry` 抽象；五套 `qa01/qa03/qa05/qa06/qa07` 文案冻结在 `profiles/marketing/text/`，注册与映射在 `packages.py` 静态完成 |
| 原子性 | 输入 / 主产物 / ERROR / SKIP 均用带 PID 的 `.part` 原子写；重分析用 `common/atomic_io.py::atomic_write_pair` 让主产物与 ERROR 两份 .part 同批提交（ERROR 先轮转、主产物后提交，后者失败时 ERROR 复原，不丢找回行）；`_ERROR_BAK` 仅作历史轮转名的清理识别；远端回传用带 PID + 序号的 `.part + rename`，任何未完成 rename 的路径都在 finally 清理；`QaOutput.__str__` 统一转义结果列中的 Tab / 换行 / 回车，保证输出恒为 38 列；并发实例不互覆盖 |
| 客户端 | `clients/` 集中外部 IO；paramiko 连接/信道带超时且异常分型（认证/参数/信道类快速失败，DNS 抖动、超时、拒连、文件未就绪可重试），aiohttp 由批次入口建一次会话、生成与重分析跨阶段复用；按 `MQ_MODEL_CONCURRENCY`（1~100）持有一组 `output/` 下固定名 token 文件，在每次请求取用（与 `BATCH_SIZE` 解耦），常驻与补跑容器共享；超时取消时用 shield 保证会话关闭 |
| 调度 | `runtime/scheduler.py` 顺序执行（无堆排序 / 状态机），固定每日唤起；`cli._supervise_profile` 监督单条调度链路；锁、配额、状态文件均为单线固定名，状态分片仅隔离常驻与补跑两个执行者 |
| 批次执行口径 | `runtime/batch.py` 是常驻与 `--once` 的唯一批次入口：锁 → 取消事件 / 批次预算 / 取数截止时间 → 心跳与状态分片 → 顺序调度 → 会话关闭 → 收尾清理 → 释放锁；补跑用独立状态分片 `.batch.once.status`，收尾移除 |
| 批次预算 | `runtime/budget.py` 纯函数单源：批次上限压在调度周期的 `MAX_CYCLE_RATIO`（2/3）内，取数窗口最多占上限 `FETCH_WINDOW_RATIO`（1/3），生效轮询次数由「窗口 ÷ 单次尝试耗时（间隔 + SFTP 固定超时）」派生，名义 `MQ_RETRY_TIMES` 另命名保留作理论容量对照，并单独为生成 / 重分析、回传与收尾预留时间 |
| 磁盘有界 | 启动前 / `--cleanup-only` / 常驻每批次收尾均由 `retention.cleanup()` 单套命名契约一次扫描覆盖全部命名契约（含 `_ERROR` / `_SKIP` / `_ERROR_BAK`）；活跃 `.part/.tmp` 有 1 小时保护 |
| 日志与退出码 | `runtime/logging_conf.py` 唯一格式定义处；0 成功、2 配置/连接错（沿 `BatchFailedError.cause` / `__cause__` 链判定）、3 运行失败（带 traceback）；常驻批次失败不退出进程，另由 `.batch.status` 暴露；SIGTERM/SIGINT 由 `cli._run_with_graceful_shutdown` 转成主任务取消，批次 finally 完成取消事件 / 心跳 / 清理 / 锁释放后才退出，状态写 failure 而非停在 running |
| 回传重试 | `pipeline/upload.py` 与取数侧对称：认证/信道类快速失败，连接暂不可用与传输中断按 `MQ_UPLOAD_RETRY_TIMES` / `MQ_UPLOAD_INTERVAL_SECONDS` 重试；put 失败清理远端 `.part` |
| 故障保护 | ERROR 明细由 `pipeline/retry.py` 按 `MQ_RETRY_ROUNDS` 有限轮重分析；收尾时若空结果占比仍超过 `MQ_MAX_EMPTY_QA_RATIO` 才判批次失败、不回传，主产物与 ERROR 明细保留，可用 `--spec 3` 继续重分析或 `--spec 4` 定点重传 |
| 启动补跑 | 每日调度：启动时检测「最近窗口已过触发时刻且产物缺失」立即补跑一次，用漏掉窗口的触发时刻而非「今天」（`MQ_CATCH_UP_ON_START` 可关），进程内最多一次，不引入 last_run 状态机 |
| 测试 | `tests/` 全离线 unittest 回归套件，含注入假模型客户端的全链路回归、输出定长契约 / 解析回滚、单线配额、统一批次链路与状态分片守卫、墙上钟分片与本地 `.part` 唯一性、远端 `.part` 清理，以及文档 / 实现 / run.sh 模式清单 / 被引用文件存在性的一致性自检；另含双 .part 提交失败回滚、脱卷状态目录判定与锁冲突告警守卫 |

---

## 2. marketing 业务线做什么

输入是 **38 列定长 TSV（`.AVL`，无表头、无引号）**：前 7 列是基础字段
（质检类型 / 通话日期 / 用户号码 / 地市名称 / 通话流水号 / 坐席文本 / 客户文本），
后 31 列是扩展槽。字段内可能出现换行符，物理行数远多于逻辑记录数，由
`contract/avl_reader.py` 按 `num_fields=38` 重组。空值记号 `\N` / `NULL` / `null`
统一归一为空串，不做 NA 推断、不改类型。

| 输出列 | 内容 |
|---|---|
| 1–5 | `type_` / `time` / `product_no` / `city_name` / `flow_num`，原样透传 |
| 6–7 | 坐席与客户文本刻意置空，避免下游定长解析被对话文本里的换行/Tab 破坏 |
| 8 | `result_time`，质检完成时间 |
| 9–38 | `res_1` … `res_30`，由各提示词包的 `mirror_dict` 从模型 JSON 键映射而来 |

契约层键名与顺序（`contract/qa_io.py` 与 `profiles/marketing/columns.py`）：输入基础字段
`BASE_INPUT_FIELDS` = `type_ / op_time / product_no / city_name / flow_num / seat_text /
user_text`（7 列），其余 31 列为扩展槽，由「从末尾计数」的槽位映射取值，
`INPUT_COLUMN_COUNT = len(BASE_INPUT_FIELDS) + INPUT_EXTENSION_SLOTS` = 38；输出 `OUTPUT_FIELDS` = `type_ / time / product_no /
city_name / flow_num / seat_text / user_text / result_time`（8 列）+ `res_1` …
`res_30`（`MAX_RES_FIELDS = 30`），`OUTPUT_COLUMN_COUNT = len(OUTPUT_FIELDS)` = 38；
两者都由 `contract/qa_io.py` 派生，不在别处硬编码 38。TSV 无表头、无引号。

提示词包键 = 第一列前 3 位，由
`profiles/marketing/__init__.py::prompt_key` 给出；注册中心覆盖 9 个类型：

| 包 | 类型 | 模型 JSON 键 → 结果列 | 输入扩展槽 |
|---|---|---|---|
| qa01 营销规范质检 | 101–105 | `res_i` → `res_{2i-1}`，`reason_i` → `res_{2i}`（i ≤ 15，30 个结果列恰好承载 15 个行为；注册时校验越界） | `pending_qc_number` = 最后一列 |
| qa03 86 呼入推荐质检 | 201 | `得分` / `打分说明` → `res_1` / `res_2` | — |
| qa05 普席退费规范质检 | 401（含 `401-流量包` 等带业务后缀） | `质检1结果` … `业务名称` → `res_1`…`res_5` | `seat_text_2` / `user_text_2` / `business_definition` = 倒数 3/2/1 列 |
| qa06 流量争议要素质检 | 301 | `key_1`…`key_4` / `reasons` → `res_1`…`res_5` | `complaint_content` = 最后一列 |
| qa07 应派未派质检 | 302 | `判定结果` / `判定说明` → `res_1` / `res_2` | — |

`contract/json_payload.py` 提供宽松 JSON 解析（支持 `<think>` 块、` ```json ` 代码块、
全角引号/冒号、值内裸引号转义、JSON 后附带解释文字），解析失败降级为空结果并写入
ERROR 明细，由重分析收尾守卫按空结果比例判定是否属于模型服务故障，而不是在解析层
吞掉异常，也不是在生成阶段提前中止导致 ERROR 明细被清理。

### 处理流水线

`runtime/batch.py::execute_batch()` 是常驻与 `--once` 共用的唯一批次入口，用
`SequentialTaskScheduler` 把四个异步任务串成一个批次，任一任务失败即中止该批次
并上抛 `BatchFailedError`。补跑只裁剪 `spec`、改用 `strict=True` 与 `once` 状态
分片，其余（预算、取消事件、心跳、会话关闭、收尾清理）与常驻完全一致：

| 顺序 | 任务 | 职责 |
|---|---|---|
| 1 | `pipeline/fetch.py::sftp_get` | 等待触发时间后，按 `MQ_INTERVAL_SECONDS` 间隔、`MQ_RETRY_TIMES` 次重试原子拉取远端输入；耗尽即抛 `SftpFetchError` |
| 2 | `pipeline/generate.py::generate_qa` | 分块读取、构造提示词、批次级复用模型会话并发调用、解析并原子写出主产物 / ERROR / SKIP；不提前拦截空结果比例，保证 ERROR 明细完整落盘 |
| 3 | `pipeline/retry.py::retry_on_error` | 对 ERROR 明细做有限轮重分析，成功行原子追加主产物、剩余行原子写回 ERROR，两份 .part 同批提交且提交失败时 ERROR 复原；无找回行的轮次不重写任何正式文件，避免主产物全量复制；收尾执行空结果占比守卫决定是否可回传 |
| 4 | `pipeline/upload.py::sftp_put` | 校验结果文件存在且非空后原子回传；失败即抛 `SftpUploadError` |

`--spec` 可只跑其中一步（1~4）。常驻模式下 `schedule_at` 每天在调度时刻唤起批次创建，
批次 `trigger_time` = 当天调度时刻 + `delay_second`；到达触发时间前的等待由 `sftp_get`
内部完成。所有同步 IO（paramiko、保留期清理、38 列 TSV 分块读取与重组）都走
`asyncio.to_thread`，不阻塞事件循环。

远端输入文件 `F09243{YYYYMMDD}000000.AVL` 由上游生成并放到 `MQ_REMOTE_INPUT_DIR`，
获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，
不提供生产取值。`sftp_get` 在轮询耗尽后抛 `SftpFetchError`，批次转 `BatchFailedError`；
常驻模式由 `_supervise_profile` 记录失败并只重启该业务线、不退出进程；`_catch_up_if_missed`
在 `run_scheduled` 启动时调用，进程内最多补跑一次，监督重启后不重复补跑。
`--once` 补跑以退出码 3 结束。属外部依赖。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt # 运行时依赖唯一事实源（精确锁定）；版本读 __version__；dev 组另含 ruff
├── REVISION                        # 无 .git 交付包的源码版本（归档日志头回落点）
├── .github/workflows/ci.yml        # 最小 CI：离线回归 + ruff + 配置自检
├── .env                            # 本交付包附带的实配
├── .env.example                    # 唯一部署模板（占位值）
├── .env.full.example               # 全量可覆盖项参考清单（契约键一律注释化）
├── .gitignore / .dockerignore       # 忽略 .idea/、.env、inbox/、output/、日志与 .part/.tmp
├── README.md / how_to_run.txt       # 架构与数据契约 / 容器运行与排障
├── Dockerfile / run.sh              # 运行时镜像 / 一键启动脚本
├── io_samples/marketing/            # 输入 / 输出对照样例（6 条记录，含字段内换行）
├── inbox/                           # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                          # 唯一输出目录（运行期生成，已忽略；含锁/状态/配额 token）
├── scripts/alert_status.py          # 状态文件告警（./run.sh alert 供编排层周期调用）
├── tests/                           # 全离线 unittest 回归套件
└── marketing_qa/                    # 可安装 Python 包
    ├── __main__.py / cli.py         # 统一入口、参数解析、常驻与退出码
    ├── config/                      # defaults.py、settings.py、env.py
    ├── contract/                    # normalize / json_payload / qa_io / avl_reader
    ├── prompts/                     # base.py（PromptPackage）、registry.py
    ├── profiles/                    # 单业务线 marketing（text/ 五套冻结文案）
    ├── common/                      # atomic_io.py（原子写/下载/取消判定）、wallclock.py（墙上钟分片等待）
    ├── pipeline/                    # fetch / generate / retry / upload +
    │                                # _batch_process.py（两阶段共用的分块处理）
    ├── runtime/                     # batch（统一批次链路）/ scheduler / retention /
    │                                # logging_conf / lock / status / healthcheck /
    │                                # model_quota / budget
    └── clients/                     # model_client.py / sftp_client.py
```

依赖方向：`cli → runtime/batch → pipeline / runtime / profiles → common / clients / contract / config`；
`common` 不反向引用任何上层，`runtime/batch.py` 是常驻与补跑共用的编排入口，不反向依赖 `cli`；
`config/settings.py` 直接引用 `profiles` 的唯一静态描述与差异
补丁，但平台公共默认在 `config/defaults.py`，`profiles` 不持有也不反向依赖 `config`；
外部 IO 只集中在 `clients/`，便于测试注入假客户端；`generate` 与 `retry` 共用
`pipeline/_batch_process.py` 的分块处理，HEALTHCHECK 与 `scripts/alert_status.py`
共用 `runtime/status.py` 的目录解析（目录拼接再复用
`config/settings.py::resolve_local_dir`）与告警判定，`pipeline/fetch.py` 与
`runtime/scheduler.py` 共用 `common/wallclock.py` 的分片等待，避免同一口径维护两份。

---

## 4. 配置

启动顺序固定为 `configure_logging → apply_env_file → resolve_profile →
Settings.from_env() → validate`。进程环境变量优先于 `.env`；`.env` 只在
启动时读一次，读取异常归退出码 2；日志只打印键名不打印值。`Settings` 实例由 `cli`
显式传给 `run()`，再由 `transport_config()` 投影成任务字典，任务侧不读环境变量、
不读全局单例。

CLI 参数默认值与开关：`--spec` 默认 0（跑全部四步，仅 `--once` 下可设 1~4）、
`--log-level` 默认 INFO；`--no-env-file` 完全跳过 `.env` 加载，只用进程环境变量。

`.env` 路径单源：`config/env.py::env_file_path()` 是唯一解析点（`MARKETING_QA_ENV_FILE`
优先，否则 `PROJECT_ROOT/.env`）。`--env-file` 只影响当前 CLI 进程，适合一次性自检 /
补跑；容器常驻部署用 `MARKETING_QA_ENV_FILE` 指定自定义路径，`run.sh` 会把它注入 `-e`，
使 HEALTHCHECK 短命进程与 CLI 读到同一份状态目录口径。

**`.env` 实配随本交付包附带**（键前缀为 `MQ_`）：
7 个生效键与 `.env.example` 完全同构；`.dockerignore` 排除它，不进镜像；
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
| 兼容键 | `MQ_PROFILES` | marketing | 单线口径下仅作历史兼容；出现非 marketing 值即报配置错 |
| 调度 | `MQ_UPDATE_HOUR` / `MQ_UPDATE_MINUTE` / `MQ_UPDATE_SECOND` | 1 / 5 / 0 | 每日唤起时刻 [契约] |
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
| 并发 | `MQ_MODEL_CONCURRENCY` | 5 | 1~100，`output/` 下单组固定名 token 文件，常驻与补跑共享；上限对齐 aiohttp 默认连接池 |
| 可观测 | `MQ_STATUS_HEARTBEAT_SECONDS` / `MQ_STATUS_STALE_SECONDS` | 60 / 300 | 批次/空闲心跳间隔 / 健康检查陈旧阈值；stale 必须大于心跳 |
| 取消收尾 | `MQ_CANCEL_GRACE_SECONDS` | 5 | 批次取消后、释放跨进程锁前给残留 IO 的收尾窗口 |
| 项目根 | `MQ_PROJECT_ROOT` | 含 `pyproject.toml` 的包根 | 回落到 cwd 仅在源码非标准布局时发生；`--check` 会校验项目布局；写在 `.env` 里不生效 |
| 补跑 | `MQ_CATCH_UP_ON_START` | true | 每日调度：最近窗口已过触发时刻且产物缺失时补跑一次，每进程最多一次；触发时刻距今超过 3 个调度周期（`CATCH_UP_MAX_CYCLES = 3`）的窗口不再补跑 |
| 清理 | `MQ_RETENTION_DAYS` / `MQ_RETENTION_DRY_RUN` | 30 / false | 本地产物保留期与演练开关 |
| 故障保护 | `MQ_MAX_EMPTY_QA_RATIO` | 0.2 | 重分析收尾后空结果占比仍超过该比例即判批次失败、不回传（产物保留）；0~1，设 1 可临时关闭 |
| SFTP | `MQ_SFTP_PORT` | 22 | 端口（出站对端端口，非监听端口） |
| 模型 | `MQ_MODEL_TEMPERATURE` / `MQ_MODEL_TIMEOUT_SECONDS` / `MQ_MODEL_MAX_RETRIES` | 0.5 / 120 / 3 | 请求参数与超时、退避重试次数 |

取值范围与缺失行为：`validate()` 逐项限定 `MQ_UPDATE_HOUR 0~23`、
`MQ_UPDATE_MINUTE / MQ_UPDATE_SECOND 0~59`、`MQ_DELAY_SECOND ≥ 0`、`MQ_BATCH_SIZE ≥ 1`、`MQ_INTERVAL_SECONDS > 0`、
`MQ_RETRY_TIMES ≥ 0`、`MQ_UPLOAD_RETRY_TIMES ≥ 1`、`MQ_UPLOAD_INTERVAL_SECONDS > 0`、
`MQ_MODEL_CONCURRENCY 1~100`、`MQ_RETENTION_DAYS ≥ 1`、`MQ_MODEL_TIMEOUT_SECONDS > 0`、
`MQ_MODEL_MAX_RETRIES ≥ 0`、`MQ_SFTP_PORT 1~65535`、`MQ_TYPE_IDS` 不能为空、
`MQ_MAX_EMPTY_QA_RATIO 0~1`、命名前缀与实际生效后缀不能为空（避免清理正则退化）、
`MQ_RETRY_ROUNDS ≥ 0`、`MQ_RETRY_INTERVAL_SECONDS ≥ 0`、
`MQ_STATUS_HEARTBEAT_SECONDS > 0`、`MQ_STATUS_STALE_SECONDS` 大于心跳间隔、
`MQ_CANCEL_GRACE_SECONDS ≥ 0`、`MQ_PROFILES` 只能为 marketing；
越界抛 `ConfigurationError` 归退出码 2。除 6 项必填凭据外，平台级键为空或未设置时
回落到合并后的默认值；契约键不受 env 影响。`--cleanup-only` 与 `--check` 以
`strict=False` 校验，不要求外部凭据；`--check` 只打印配置摘要，不创建目录、
不做清理、不连外部服务。

SFTP 连接超时（连接 / banner / 认证 30s、信道 60s）在 `clients/sftp_client.py` 汇总为
`SFTP_TIMEOUT_TOTAL = 150s`，`runtime/budget.py` 的 IO 开销与 `run.sh` 的优雅停止下限
`MIN_STOP_TIMEOUT` 都由它加上 `MQ_CANCEL_GRACE_SECONDS` 派生，不占用新的环境变量。
这些同步 IO 跑在 `asyncio.to_thread`，取消事件只能阻止后续落正式名、不能中断已启动
的传输，故 `run.sh` 的 `STOP_TIMEOUT` 默认 180s（在派生下限之上留余量）。

### 业务线预设（单线固定）

`profiles/marketing/__init__.py::SETTING_DEFAULTS` 给出与平台公共默认的差异：
`update_hour=1`、`update_minute=5`、`type_ids`（9 个）、`input_prefix=F09243`、
`output_prefix_csv=WA0296`、`input_suffix=AVL`、两个远端目录均为
`/ftpdata2/data_reverse/wangsi`。`profiles/__init__.py::MARKETING_PROFILE` 在导入时
一次性构造，是全项目唯一的业务线静态描述。

---

## 5. 长期运行与故障恢复

| 风险 | 兜底 |
|---|---|
| 上游晚到吃满整天 | `runtime/budget.py` 把批次上限压在调度周期的 2/3 内（16h），取数窗口最多占上限 1/3（5.33h），生效轮询 25 次（5.33h ÷ 750s，单次 = 600s 间隔 + 150s 固定超时；名义 `MQ_RETRY_TIMES=120` 仅作理论容量对照），并单独预留生成 / 重分析、回传与收尾时间；到点未就绪抛 `SftpFetchError` |
| 批次重叠 / 重复回传 | 进程内 `asyncio.Lock` + `output/.batch.lock` fcntl 排他；冲突时补跑拒绝执行并写 once 状态分片（拒绝原因可被 `./run.sh alert` 读到，之后按孤儿规则回收）、常驻跳过本次调度并写入失败状态 |
| 补跑无截止 / 取消后仍回传 / 进展不可见 | 补跑与常驻共用 `runtime/batch.py`：同样有 `wait_for` 批次超时、取消事件（阻止同步 IO 与远端落正式名）、取数截止时间、心跳与收尾清理；状态写独立分片 `.batch.once.status`，HEALTHCHECK 与 `./run.sh alert` 可见，收尾移除不留陈旧告警 |
| 崩溃 / 漏跑 | `_catch_up_if_missed` 在启动时检测最近窗口，用漏掉窗口的触发时刻补跑一次（`MQ_CATCH_UP_ON_START` 可关），进程内最多一次，监督重启后不重复补跑，不引入 last_run 状态机 |
| 批次失败但进程存活 | 结果写 `.batch.status`；编排层周期调用 `./run.sh alert`，连续失败即告警并建议补跑 |
| 超时取消留下未关闭连接 | `runtime/batch.py::run_scheduler` 以 `asyncio.shield` 保证 `aclose()` 跑完，配合 `MQ_CANCEL_GRACE_SECONDS` 收尾窗口，常驻进程不累积 aiohttp 会话 |
| 空闲心跳日志噪声 | 只有「本应到点的最后一片睡完仍未到目标时刻」才告警，普通分片静默；分片循环与告警判定统一在 `common/wallclock.py`，取数等待与调度空闲等待共用一份实现 |
| 配置开关拼错静默生效 | `_read_env` 的 bool 键按白名单解析，非法值直接抛 `ConfigurationError`（退出码 2），不再静默变成 False 后真删文件或关掉启动补跑 |
| 等待配额无上限 / token 打开失败被当成请求失败 | `ModelQuotaTimeoutError` 按「模型超时 × 最大重试次数」给 `acquire` 设上限；`os.open` 异常单独记录并跳过该 token，不再混入客户端通用重试分支 |
| 本地 `.part` 被超时残留线程与新一轮重试同时写 | `atomic_io.part_path()` 带 PID + 递增序号，与远端回传侧同口径；`tests/test_hardening.py` 守卫唯一性 |
| 版本与运行代码对不上 | 镜像只装 `marketing_qa/` 包副本，运行代码始终由挂卷项目根提供；`run.sh` 归档日志头写入镜像引用与 `SOURCE_REVISION`，回落链为「显式环境变量 > `git rev-parse` > 项目根 `REVISION` 文件 > unknown」，无 `.git` 的 codeload/自包含归档由 `REVISION`（与 `__version__` 同源）兜底；一次性模式用 `--no-healthcheck` 关闭镜像级健康检查 |
| 进程被外部杀掉留下半成品 | `run.sh stop` 先 `docker stop -t STOP_TIMEOUT`（默认 180s）发 SIGTERM，取消沿监督循环传到批次 finally：取消事件、收尾清理、`cancel_grace_seconds`（超时/取消都生效）、锁释放均执行完再归档日志与删容器；不要用 `docker kill` 绕过 |
| 补跑容器被强杀留下状态分片 | `.batch.once.status` 正常收尾自行移除；被 OOM / `docker kill` 强杀后残留超过 2 个陈旧周期即由 `runtime/status.py::collect_statuses` 判为孤儿并回收，HEALTHCHECK 与 `./run.sh alert` 不再误报 |
| 磁盘无界 | 启动前 / `--cleanup-only` / 常驻每批次收尾均由 `cleanup` 单套契约一次扫描；活跃 `.part/.tmp` 统一 1 小时保护；`run.log` 按 `${LOG_FILE}.since` 游标增量归档并截断轮转，容器 json-file 日志独立轮转 |
| 改动没人兜底 | `tests/` 全离线 unittest 回归（含 `tests/test_doc_consistency.py` 的文档/模式清单/忽略规则一致性守卫）、`--check` 自检，以及 `.github/workflows/ci.yml` 的最小 CI（回归 + `python -m ruff check .` + 配置自检） |

调度固定为每日一次。回传阶段失败（主产物已落正式名）**不在**
启动补跑范围内：由告警暴露后用
`python3 -m marketing_qa --once <日期> --spec 4` 定点重传，
避免重新生成并覆盖远端同名文件。

告警闭环示例（crontab，每 5 分钟）：

```
*/5 * * * * cd <项目根> && ./run.sh alert >/dev/null || 通知值班
```

---

## 6. 测试与运行

```
python3 -m unittest discover -s tests -v     # 全离线回归，不连任何外部服务
python3 -m marketing_qa --check              # 配置自检，不创建目录 / 不连外部
python3 -m marketing_qa --once 2026-12-24 --spec 2
python3 -m marketing_qa --cleanup-only
python3 scripts/alert_status.py               # 按状态文件告警
./run.sh                                     # 后台常驻（详见 how_to_run.txt）
./run.sh alert                                # 容器内等价的告警入口
```

---

## 7. 整改记录与验证

本次整改按「验收链 → 单线收敛 → 双口径收敛 → 健壮性 → 可观测与守卫」五步顺序执行，
基线为 `codeload` 取回的 `master` 归档包，不涉及凭据内容调整。各步口径已分别写入
第 1~6 章，这里只留对照清单与验证结果。

| 顺序 | 落点 | 关键改动 |
|---|---|---|
| 1 | 验收链 | 新增 `.github/workflows/ci.yml`（离线回归 + `pip install -e '.[dev]'` + ruff + `--check`），删除误提交的 `.idea/`；原包 2 failures + 1 error 消除 |
| 2 | 单线收敛 | 删 `PROFILE_NAMES` / `_PROFILE_BUILDERS` / `get_profile()` / `settings_map` / `run_all_scheduled` / `asyncio.gather` / `--profile`，改为唯一 `MARKETING_PROFILE` 与单个 `Settings` 显式下传；锁、配额、状态、清理均改固定名，`cleanup_many()` 删除；`.env` 生效键 8 → 7 |
| 3 | 双口径收敛 | `RETRY_TIMES` 只保留生效值（`task_pipeline` 唯一注入），名义值另命名；生效轮询按「间隔 + 150s 固定超时」截断为 25 次；38 列由 `contract/qa_io.py` 派生；`SFTP_TIMEOUT_TOTAL=150` 派生出 `MIN_STOP_TIMEOUT=155` |
| 4 | 健壮性 | `atomic_write_pair` 让主产物与 ERROR 两份 `.part` 同批提交、失败时 ERROR 复原；`--check` 升级为项目布局强校验 |
| 5 | 可观测与守卫 | 状态目录缺失直接判 unhealthy；锁冲突写 once 分片供 `./run.sh alert` 读取；文档守卫改为结构化断言（章节 / 表格列头 / 配置键声明表覆盖、逐行解析注释键） |

验证结果（全离线，不连外部服务）：

```
python3 -m unittest discover -s tests -v   # Ran 136 tests, OK
python3 -m ruff check .                    # All checks passed!
python3 -m marketing_qa --check            # 退出码 0
python3 -m marketing_qa --cleanup-only     # 退出码 0
bash -n run.sh                             # OK
```

`--check` 摘要：批次上限 16.00h、取数窗口 5.33h、生效轮询 25 次（名义 120 次）、
回传预留 630s、`.part` 活跃保护 3600s。
