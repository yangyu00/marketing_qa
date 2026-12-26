#!/usr/bin/env bash
# marketing_qa 部署侧运行器
set -euo pipefail

IMAGE="${IMAGE:-docker.io/library/marketing_qa:selfcontained}"
CONTAINER_NAME="${CONTAINER_NAME:-marketing_qa}"
ACTIVE_CONTAINER_NAME="$CONTAINER_NAME"
WORKING_DIR="${WORKING_DIR:-/app}"
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${PROJECT_ROOT_OVERRIDE:-${PROJECT_ROOT}}"
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
SECCOMP_OPT="${SECCOMP_OPT:-unconfined}"     # 0=不传 --security-opt；其它值=自定义 profile
TZ_VALUE="${TZ:-Asia/Shanghai}"

LOG_FILE="${MQ_RUN_LOG:-${PROJECT_ROOT}/output/run.log}"
RUN_LOG_MAX_BYTES="${RUN_LOG_MAX_BYTES:-20971520}"   # 20 MiB
DOCKER_LOG_LIMIT="${DOCKER_LOG_LIMIT:-1}"
DOCKER_LOG_MAX_SIZE="${DOCKER_LOG_MAX_SIZE:-10m}"
DOCKER_LOG_MAX_FILE="${DOCKER_LOG_MAX_FILE:-3}"
RESTART_POLICY="${RESTART_POLICY:-unless-stopped}"
PULL_POLICY="${PULL_POLICY:-never}"   # 只用本地已 load 的引用，不回源 registry
STARTUP_CHECK_SECONDS="${STARTUP_CHECK_SECONDS:-3}"
STOP_TIMEOUT="${STOP_TIMEOUT:-180}"       # docker stop 等待应用优雅收尾的秒数（留余量）
# 下限口径由源码派生：SFTP 固定超时合计 + 平台默认取消收尾窗口，派生失败时回落 155s。
# 同步 IO 跑在 asyncio.to_thread 里不可取消，低于该值会强杀掉批次 finally。
MIN_STOP_TIMEOUT="$(PYTHONPATH="$PROJECT_ROOT" python3 -c '
from marketing_qa.clients.sftp_client import SFTP_TIMEOUT_TOTAL
from marketing_qa.config.defaults import PLATFORM_SETTING_DEFAULTS
print(SFTP_TIMEOUT_TOTAL + PLATFORM_SETTING_DEFAULTS["cancel_grace_seconds"])
' 2>/dev/null || echo 155)"
if ! [[ "$MIN_STOP_TIMEOUT" =~ ^[0-9]+$ ]]; then MIN_STOP_TIMEOUT=155; fi
# 源码版本回落链：显式 SOURCE_REVISION > git > REVISION 文件 > unknown
# codeload/自包含归档不含 .git，REVISION 由发布流程写入，避免归档头出现 commit=unknown
if [[ -z "${SOURCE_REVISION:-}" ]]; then
    SOURCE_REVISION="$(git -C "$PROJECT_ROOT" rev-parse --short HEAD 2>/dev/null || true)"
    if [[ -z "$SOURCE_REVISION" && -f "$PROJECT_ROOT/REVISION" ]]; then
        SOURCE_REVISION="$(head -c 200 "$PROJECT_ROOT/REVISION" | tr -d '\r\n')"
    fi
    SOURCE_REVISION="${SOURCE_REVISION:-unknown}"
fi

if ! [[ "$STARTUP_CHECK_SECONDS" =~ ^[0-9]+$ ]]; then
    echo "错误: STARTUP_CHECK_SECONDS 只能是非负整数，当前值 '$STARTUP_CHECK_SECONDS'" >&2
    exit 2
fi
if ! [[ "$STOP_TIMEOUT" =~ ^[0-9]+$ ]]; then
    echo "错误: STOP_TIMEOUT 只能是非负整数，当前值 '$STOP_TIMEOUT'" >&2
    exit 2
fi
if (( STOP_TIMEOUT < MIN_STOP_TIMEOUT )); then
    echo "警告: STOP_TIMEOUT=${STOP_TIMEOUT}s < 派生下限 ${MIN_STOP_TIMEOUT}s（SFTP 超时合计 + 取消收尾窗口），" \
         "docker stop 可能强杀掉批次 finally" >&2
fi
if [[ -n "${DETACH:-}" ]]; then DETACH_EXPLICIT=1; else DETACH_EXPLICIT=0; fi
DETACH="${DETACH:-1}"
if [[ "$DETACH" != "0" && "$DETACH" != "1" ]]; then
    echo "错误: DETACH 只能是 0（前台）或 1（后台），当前值 '$DETACH'" >&2
    exit 2
fi

# 全局选项（必须写在模式之前）
while [[ $# -gt 0 ]]; do
    case "$1" in
        --seccomp)
            [[ $# -ge 2 ]] || { echo "错误: --seccomp 需要 unconfined / 0 / profile 路径" >&2; exit 2; }
            SECCOMP_OPT="$2"; shift 2 ;;
        *) break ;;
    esac
done

SINCE_FILE="${LOG_FILE}.since"

archive_logs() {
    mkdir -p "$(dirname -- "$LOG_FILE")" 2>/dev/null || {
        echo "警告: 无法创建日志目录 $(dirname -- "$LOG_FILE")" >&2
        return 0
    }
    # 只追加上次归档以来的增量：全量重复追加会在几次重启后顶满 20 MiB 归档
    local since=""
    if [[ -f "$SINCE_FILE" ]]; then
        since="$(head -c 64 "$SINCE_FILE" | tr -d '\r\n')"
    fi
    local -a log_args=(--timestamps)
    if [[ -n "$since" ]]; then log_args+=(--since "$since"); fi
    {
        printf '\n===== %s  container=%s image=%s commit=%s =====\n' \
            "$(date '+%Y-%m-%d %H:%M:%S %z')" "$ACTIVE_CONTAINER_NAME" \
            "$IMAGE" "$SOURCE_REVISION"
        docker logs "${log_args[@]}" "$ACTIVE_CONTAINER_NAME" 2>&1 || true
    } >> "$LOG_FILE" || echo "警告: 日志归档写入失败: $LOG_FILE" >&2
    date -u '+%Y-%m-%dT%H:%M:%SZ' > "$SINCE_FILE" 2>/dev/null || true
    trim_run_log
}

trim_run_log() {
    [[ -f "$LOG_FILE" ]] || return 0
    local size keep
    size="$(stat -c %s "$LOG_FILE" 2>/dev/null || printf '0')"
    if ! [[ "$size" =~ ^[0-9]+$ ]] || (( size <= RUN_LOG_MAX_BYTES )); then
        return 0
    fi
    keep=$(( RUN_LOG_MAX_BYTES / 2 ))
    if tail -c "$keep" "$LOG_FILE" > "${LOG_FILE}.trim" 2>/dev/null \
        && mv -f "${LOG_FILE}.trim" "$LOG_FILE" 2>/dev/null; then
        echo "归档日志超过 ${RUN_LOG_MAX_BYTES} 字节，已保留最近 ${keep} 字节: $LOG_FILE" >&2
    else
        rm -f "${LOG_FILE}.trim" 2>/dev/null || true
    fi
}

prepare_name() {
    docker inspect "$ACTIVE_CONTAINER_NAME" >/dev/null 2>&1 || return 0
    local state code
    state="$(docker inspect -f '{{.State.Status}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo unknown)"
    if [[ "$state" == "running" ]]; then
        echo "错误: 容器 $ACTIVE_CONTAINER_NAME 正在运行；用 ./run.sh logs 看日志，或 ./run.sh stop 停止后重试" >&2
        exit 1
    fi
    code="$(docker inspect -f '{{.State.ExitCode}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo '?')"
    archive_logs
    echo "发现上次退出的容器（status=$state, exit=$code），日志已归档到 $LOG_FILE，清理后继续启动"
    docker rm -f "$ACTIVE_CONTAINER_NAME" >/dev/null || true
}

# 模式唯一清单：case 分支与 how_to_run.txt 由
# tests/test_doc_consistency.py::test_run_sh_modes_are_in_sync 守卫一致性
MODES=(schedule all once check cli exec cleanup alert test shell logs stop rm help)

usage() {
    cat <<'EOF'
用法: ./run.sh [--seccomp unconfined|0|<profile.json>] [模式] [参数...]

模式（详见 how_to_run.txt 第 3/4/7 节；增删模式须同步改本 usage()）:
  schedule/all        默认：后台启动常驻调度，运行固定单业务线 marketing
  once YYYY-MM-DD     立即跑一次流水线（独立容器；可加 --spec 1|2|3|4）
  check               python3 -m marketing_qa --check 离线自检（独立容器）
  cli <参数...>        透传参数给 python3 -m marketing_qa（独立容器）
  exec <命令...>       透传任意命令覆盖 CMD（独立容器；scratch 归档镜像用它替代 shell）
  cleanup             python3 -m marketing_qa --cleanup-only 保留期清理（独立容器）
  alert               python3 scripts/alert_status.py 按状态文件告警（供编排层周期调用）
  test                python3 -m unittest discover -s tests -v 离线回归（独立容器）
  shell               进入 /bin/sh（独立容器；仅标准 Dockerfile 镜像有 shell）
  logs                跟踪常驻容器日志（docker logs -f，不停容器）
  stop（或 rm）       先 SIGTERM 优雅停止，再归档日志并删除常驻容器（释放容器名）
  help                显示本帮助

全局选项:
  --seccomp <值>      unconfined（默认）/ 0（不传 --security-opt）/ 自定义 profile 路径

环境变量:
  IMAGE=...                     镜像名，默认 docker.io/library/marketing_qa:selfcontained
                              （与归档声明的规范化引用名一致，可直接命中本地 load 结果）
  PULL_POLICY=never             --pull 取值（never=只用本地引用，不回源 registry）
  CONTAINER_NAME=...            常驻容器名，默认 marketing_qa
  WORKING_DIR=...               容器工作目录，默认 /app
  PROJECT_ROOT_OVERRIDE=...     覆盖项目根（默认 run.sh 所在目录）
  DETACH=1                      后台运行（默认，docker run -d，不加 --rm）
  DETACH=0                      前台运行（--rm -i [-t]，退出即清理）
  SECCOMP_OPT=unconfined        seccomp 设置，0 关闭 / 其它值换自定义 profile
  TZ=Asia/Shanghai              注入 -e TZ（调度与文件名日期按本地时间）
  STARTUP_CHECK_SECONDS=3       后台启动后的秒退检测等待秒数，0 = 关闭
  STOP_TIMEOUT=180              stop 时 docker stop 等待优雅收尾的秒数
                                （应 >= 派生下限 155 = SFTP 超时 150s + 收尾窗口 5s）
  MQ_RUN_LOG=...                日志归档路径，默认 <项目根>/output/run.log（挂载卷内）
                                （增量游标 <MQ_RUN_LOG>.since 同目录，自动维护）
  RUN_LOG_MAX_BYTES=20971520    归档日志上限，超过后只保留最近一半
  RESTART_POLICY=unless-stopped 长驻容器退出后的重启策略（no = 关闭）
  DOCKER_LOG_LIMIT=1            1=限制容器 json-file 日志；非 json-file 驱动设 0
  DOCKER_LOG_MAX_SIZE=10m       容器单份日志上限
  DOCKER_LOG_MAX_FILE=3         容器日志保留份数
  MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD=0   HEALTHCHECK 连续失败阈值（0=默认关闭）
  MARKETING_QA_ENV_FILE=...            自定义 .env 路径（注入 -e，CLI 与 HEALTHCHECK 同源）
  SOURCE_REVISION=...                  覆盖归档日志里的源码版本（默认 git > REVISION 文件 > unknown）

.env 凭据: MQ_* 由应用 config/env.py 读取；镜像内不含任何凭据值。
  自定义 .env 路径请用 MARKETING_QA_ENV_FILE 指定（run.sh 注入 -e 供 HEALTHCHECK 读到）；
  --env-file 只影响当前 CLI 进程，适合一次性自检/补跑。

告警闭环（编排层周期调用，例如 crontab 每 5 分钟）:
  */5 * * * * cd <项目根> && ./run.sh alert >/dev/null || 通知值班
  ./run.sh alert --max-consecutive 2

一次性/交互模式（once/check/cli/exec/cleanup/alert/test/shell）未显式设 DETACH 时自动保持前台。
后台模式不使用 --rm：启动失败时容器与日志都保留，排查用 ./run.sh logs 或
less output/run.log；排查完 ./run.sh stop，下次 ./run.sh 会归档旧日志再重建。

示例:
  ./run.sh                                  # 默认 schedule，后台常驻
  IMAGE=<ID> ./run.sh check          # 用 IMAGE ID 直跑，绕开 tag 解析歧义
  DETACH=0 ./run.sh schedule                # 前台复现启动错误
  ./run.sh once 2026-12-24 --spec 2
  ./run.sh check
  ./run.sh exec python3 -c 'import os;print(os.getuid(),os.getgid())'
  ./run.sh test
  ./run.sh logs
  ./run.sh stop
EOF
    printf '  全部模式: %s\n' "${MODES[*]}"
}

MODE="${1:-schedule}"
if [[ $# -gt 0 ]]; then shift; fi

case "$MODE" in
    schedule|all)
        CMD=(python3 -m marketing_qa)
        if [[ $# -gt 0 ]]; then CMD+=("$@"); fi
        ;;
    once)
        if [[ $# -lt 1 ]]; then
            echo "错误: once 模式需要日期参数，例如 ./run.sh once 2026-12-24" >&2
            usage >&2; exit 2
        fi
        CMD=(python3 -m marketing_qa --once "$1"); shift
        if [[ $# -gt 0 ]]; then CMD+=("$@"); fi
        # --spec 的取值校验由 CLI argparse 统一负责，此处不再重复一份口径
        ;;
    check)      CMD=(python3 -m marketing_qa --check "$@") ;;
    cli)        CMD=(python3 -m marketing_qa "$@") ;;
    exec)
        [[ $# -ge 1 ]] || { echo "错误: exec 模式需要命令" >&2; usage >&2; exit 2; }
        CMD=("$@")
        ;;
    cleanup)    CMD=(python3 -m marketing_qa --cleanup-only) ;;
    alert)      CMD=(python3 scripts/alert_status.py "$@") ;;
    test)       CMD=(python3 -m unittest discover -s tests -v) ;;
    shell)      CMD=(/bin/sh) ;;
    logs)
        if ! docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
            echo "容器 $CONTAINER_NAME 不存在（可能已被 --rm 清理）；持久日志见 $LOG_FILE" >&2
            exit 1
        fi
        echo "跟踪 $CONTAINER_NAME 日志（Ctrl+C 只退出跟踪，不会停容器）"
        exec docker logs -f "$CONTAINER_NAME"
        ;;
    stop|rm)
        if docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
            state="$(docker inspect -f '{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo unknown)"
            if [[ "$state" == "running" ]]; then
                echo "发送 SIGTERM 并等待至多 ${STOP_TIMEOUT}s（应用侧优雅取消与批次收尾）"
                docker stop -t "$STOP_TIMEOUT" "$CONTAINER_NAME" || \
                    echo "警告: 优雅停止未完成，后续将强制清理容器" >&2
            fi
            archive_logs
            docker rm -f "$CONTAINER_NAME"
            echo "已停止并删除容器 $CONTAINER_NAME；日志归档: $LOG_FILE"
        else
            echo "容器 $CONTAINER_NAME 不存在（可能已被 --rm 清理）；持久日志见 $LOG_FILE"
        fi
        exit 0
        ;;
    help|-h|--help) usage; exit 0 ;;
    *) echo "错误: 未知模式 '$MODE'" >&2; usage >&2; exit 2 ;;
esac

if [[ "$DETACH_EXPLICIT" == "0" ]]; then
    case "$MODE" in
        once|check|cli|exec|cleanup|alert|test|shell) DETACH=0 ;;
    esac
fi
case "$MODE" in
    once|check|cli|exec|cleanup|alert|test|shell)
        ACTIVE_CONTAINER_NAME="${CONTAINER_NAME}-task-$(date +%Y%m%d%H%M%S)-$$" ;;
    *) prepare_name ;;
esac

# ---- 运行时公共段落位：变量 -> DOCKER_ARGS（后台/前台/一次性任务都生效）----
DOCKER_ARGS=(
    --name "$ACTIVE_CONTAINER_NAME"
    --user "${HOST_UID}:${HOST_GID}"
    -v "${PROJECT_ROOT}:${WORKING_DIR}"
    -w "${WORKING_DIR}"
    -e PYTHONUNBUFFERED=1
    -e PYTHONDONTWRITEBYTECODE=1
    -e "TZ=${TZ_VALUE}"
    --pull "$PULL_POLICY"
)
# 镜像级 HEALTHCHECK 只适用于常驻容器；一次性/交互模式 PID 1 不是 marketing_qa，
# 不禁用会在长任务里被误判为 unhealthy
case "$MODE" in
    once|check|cli|exec|cleanup|alert|test|shell) DOCKER_ARGS+=(--no-healthcheck) ;;
esac
if [[ "$SECCOMP_OPT" != "0" ]]; then
    DOCKER_ARGS+=(--security-opt "seccomp=${SECCOMP_OPT}")
fi
if [[ -n "${MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD:-}" ]]; then
    DOCKER_ARGS+=(-e "MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD=${MARKETING_QA_FAILURE_UNHEALTHY_THRESHOLD}")
fi
# 自定义 .env 路径：CLI 与 HEALTHCHECK 短命进程共用同一路径解析点，避免状态目录分叉
if [[ -n "${MARKETING_QA_ENV_FILE:-}" ]]; then
    DOCKER_ARGS+=(-e "MARKETING_QA_ENV_FILE=${MARKETING_QA_ENV_FILE}")
fi

if [[ "$DETACH" == "1" ]]; then
    DOCKER_ARGS+=(-d)
    case "$MODE" in
        schedule|all)
            DOCKER_ARGS+=(--restart "$RESTART_POLICY")
            if [[ "$DOCKER_LOG_LIMIT" == "1" ]]; then
                DOCKER_ARGS+=(
                    --log-opt "max-size=${DOCKER_LOG_MAX_SIZE}"
                    --log-opt "max-file=${DOCKER_LOG_MAX_FILE}"
                )
            fi
            ;;
    esac
else
    DOCKER_ARGS+=(--rm -i)
    if [[ -t 0 ]]; then DOCKER_ARGS+=(-t); fi
fi

# ---- 启动回显 ----
echo "模式 : $MODE"
echo "容器 : $ACTIVE_CONTAINER_NAME"
echo "镜像 : $IMAGE (--pull=$PULL_POLICY，规范化引用名)"
echo "源码 : commit=$SOURCE_REVISION （已写入 $LOG_FILE 归档头；tag 不绑定源码版本）"
echo "挂载 : $PROJECT_ROOT -> $WORKING_DIR （整个项目）"
echo "用户 : ${HOST_UID}:${HOST_GID} （非 root，与当前终端一致）"
if [[ "$SECCOMP_OPT" == "0" ]]; then
    echo "seccomp : 未启用（SECCOMP_OPT=0，运行时参数，不进镜像 config）"
else
    echo "seccomp : ${SECCOMP_OPT} （运行时参数，不进镜像 config）"
fi
echo "时区 : -e TZ=${TZ_VALUE}"
if [[ -n "${MARKETING_QA_ENV_FILE:-}" ]]; then
    echo "配置 : -e MARKETING_QA_ENV_FILE=${MARKETING_QA_ENV_FILE} （CLI 与 HEALTHCHECK 同源）"
fi
echo "命令 : ${CMD[*]}"
if [[ "$DETACH" == "1" ]]; then
    echo "运行 : 后台（失败时保留容器与日志，不自动删除）"
else
    echo "运行 : 前台（DETACH=0，占用终端）"
fi

if [[ "$DETACH" == "1" ]]; then
    if ! CONTAINER_ID="$(docker run "${DOCKER_ARGS[@]}" "$IMAGE" "${CMD[@]}")"; then
        echo "错误: docker run 创建容器失败（镜像 $IMAGE 是否存在？）" >&2
        exit 1
    fi
    echo "容器ID: $CONTAINER_ID"

    if [[ "$STARTUP_CHECK_SECONDS" != "0" ]]; then
        sleep "$STARTUP_CHECK_SECONDS"
        restarts="$(docker inspect -f '{{.RestartCount}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo 0)"
        if [[ "$restarts" =~ ^[0-9]+$ ]] && (( restarts > 0 )); then
            echo "警告: 容器已自动重启 ${restarts} 次（可能处于崩溃循环），请查 ./run.sh logs" >&2
        fi
        state="$(docker inspect -f '{{.State.Status}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo missing)"
        if [[ "$state" != "running" && "$state" != "missing" ]]; then
            code="$(docker inspect -f '{{.State.ExitCode}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo '?')"
            archive_logs
            echo "----- 启动日志（已归档到 $LOG_FILE）-----"
            docker logs "$ACTIVE_CONTAINER_NAME" 2>&1 || true
            echo "------------------------------------------"
            if [[ "$code" != "0" ]]; then
                echo "启动失败（exit=$code），容器已保留为 $ACTIVE_CONTAINER_NAME" >&2
                exit 1
            fi
            echo "容器已正常结束（exit=0），自动清理"
            docker rm -f "$ACTIVE_CONTAINER_NAME" >/dev/null || true
            exit 0
        fi
    fi
    echo "看日志: docker logs -f $ACTIVE_CONTAINER_NAME   （常驻容器可用 ./run.sh logs）"
    echo "日志归档: $LOG_FILE （stop 时写入，容器删除后仍可查）"
    echo "停服务: ./run.sh stop   （归档日志后删除容器，释放容器名）"
    exit 0
fi
exec docker run "${DOCKER_ARGS[@]}" "$IMAGE" "${CMD[@]}"
