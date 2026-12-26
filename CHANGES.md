# marketing_qa 结构整改说明

按「验收链 → 单线收敛 → 双口径收敛 → 健壮性 → 可观测与守卫」五步顺序改造。
基线为 codeload 取回的 `master` 归档包；不涉及凭据内容调整。

## 1. 让验收链变绿

- 新增 `.github/workflows/ci.yml`：离线回归 + `pip install -e '.[dev]'` + ruff + `--check`。
- 删除误提交的 `.idea/`（7 个 IDE 文件），与 `.gitignore` / `.dockerignore` /
  `test_no_ide_artifacts` 的口径一致。
- 结果：原包 `unittest discover` 的 2 failures + 1 error 消失，132 用例全绿。

## 2. 单线收敛

- `profiles/__init__.py`：删除注册表 `_PROFILE_BUILDERS` / `PROFILE_NAMES` /
  `get_profile()`，改为导入时构造唯一 `MARKETING_PROFILE`。
- `config/settings.py`：`resolve_profiles()` → `resolve_profile()`（只校验历史
  `MQ_PROFILES` 键、固定返回 marketing）；`contract_fields()` 与
  `reject_contract_overrides()` 不再接启用集合；`from_env()` 去掉 `profile` 参数。
- `cli.py`：删除 `settings_map` / `run_all_scheduled` / `asyncio.gather` /
  `--profile` 开关，改为单个 `Settings` 显式下传、单条监督链路；启动补跑 guard
  由按线 set 改为进程内 bool。
- 按线分片全部改为固定名：`.batch.lock`、`.batch.status`、`.batch.once.status`、
  `.model_quota.<index>.token`；状态分片仅按执行者（常驻 / 补跑）区分。
- `model_quota`：`MODEL_QUOTA` 单对象 + `set_quota()` / `quota()`。
- `retention`：删除 `cleanup_many()`，只保留 `cleanup()` 单套契约一次扫描。
- `.env` / `.env.example` 去掉 `MQ_PROFILES` 实配键，生效键 8 → 7；文档、
  run.sh 示例、Dockerfile 注释与全部测试同步改为单线口径。

## 3. 收敛双口径

- `transport_config()` 不再投影 `RETRY_TIMES`；`task_pipeline()` 唯一注入生效值
  `RETRY_TIMES` 与另命名的 `NOMINAL_RETRY_TIMES`，`execute_batch()` 不再二次覆盖。
  `SftpFetchError` 文案带上名义 / 生效对照。
- `effective_fetch_retries()` 分母改为 `attempt_seconds(settings)` = 轮询间隔 +
  SFTP 固定超时；`5.33h ÷ 750s` → 生效轮询 **25 次**（原 32 次虚高），日志分母
  与 `FETCH_DEADLINE` 真正一致。文档与 `--check` 输出同步改为 25 次。
- 38 列契约收成单一来源：`contract/qa_io.py` 由
  `len(BASE_INPUT_FIELDS) + INPUT_EXTENSION_SLOTS` 与 `len(OUTPUT_FIELDS)` 派生
  输入 / 输出列数；`profiles/marketing/columns.py` 只做再导出；
  `avl_reader.read_fixed_field_tsv` 默认值引用该常量；测试断言也不再硬编码 38。
- 超时常量派生链：`sftp_client.SFTP_TIMEOUT_TOTAL = 150` →
  `budget.SFTP_ATTEMPT_IO_OVERHEAD` 与 `run.sh MIN_STOP_TIMEOUT`（150 + 5 = 155，
  由 `python3 -c` 从源码常量求值）；`STOP_TIMEOUT` 默认 180 仅作为留余量的运行参数。
  README / how_to_run.txt / run.sh usage 的 "写死 180s 下限" 全部改为派生口径。
- 顺带统一 `_read_env` 的 int / float 错误分型为 `ConfigurationError`。

## 4. 两处健壮性

- 新增 `common/atomic_io.py::atomic_write_pair`：主产物与 ERROR 两份 `.part`
  同批提交（ERROR 先轮转、主产物后提交），主产物提交失败时用硬链接备份复原
  ERROR，避免「找回行既不在主产物也不在 ERROR」；不提交时两份 `.part` 全清理。
  `pipeline/retry.py` 改用它，`_ERROR_BAK` 降级为历史轮转名、仅供保留期清理识别。
- `--check` 由弱判断升级为项目布局强校验：
  `pyproject.toml` / `run.sh` / `.env.example` / `marketing_qa` 包必须齐全；
  `_resolve_project_root()` 的 cwd 回落也要求 cwd 含 `pyproject.toml`，安装到
  site-packages 或陌生目录启动会明确报错而不是静默用别的 `.env` / `output`。
- 新增回归：主产物提交失败时 ERROR 复原、布局不全时 `--check` 拒绝。

## 5. 加固可观测与守卫

- `healthcheck.check()` 先要求状态目录存在：脱卷 / 挂卷未挂载直接判 unhealthy，
  不再用「启动期」恒真掩盖；目录存在但无状态文件才按启动期判健康。
- `acquire_batch_lock()` 在补跑锁冲突时写一次 once 状态分片并留下拒绝原因，
  `./run.sh alert` 可读到；之后由孤儿分片规则回收。
- `tests/test_doc_consistency.py`：`test_requirements_are_pinned` 去掉
  「依赖恰好 2 行」硬编码，改为逐行 pinned + pyproject 动态依赖 + 源码确有惰性导入；
  `test_readme_sections` 改为章节标题 / 表格列头 / 配置键声明表覆盖；
  `test_contract_keys_documented` 改为逐行解析注释键与 `contract_fields()` 比对。
  run.sh 模式 / usage / 忽略规则的结构守卫保留。
- 新增回归：状态目录缺失判不健康、锁冲突告警可读。

## 验证结果

```
python3 -m unittest discover -s tests -v   # Ran 136 tests, OK
python3 -m ruff check .                    # All checks passed!
python3 -m marketing_qa --check            # 退出码 0，生效轮询 25 次
python3 -m marketing_qa --cleanup-only     # 退出码 0
bash -n run.sh                             # OK
```

`--check` 摘要：批次上限 16.00h、取数窗口 5.33h、生效轮询 25 次（名义 120 次）、
回传预留 630s、`.part` 活跃保护 3600s。
