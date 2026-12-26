# marketing_qa Dockerfile
# 依赖层单独成层、源码层在后；运行期 -v <项目根>:/app 挂卷覆盖源码层。
FROM python:3.12-slim

# 调度时刻与文件名内 14 位时间戳按进程本地时间计算，需要 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app

WORKDIR /app

# ---- 依赖层（单独成层）----
# requirements.txt 唯一事实源：aiohttp==3.13.5 / paramiko==3.5.1
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# ---- 源码层（在依赖层之后）----
# 脱卷时只需 marketing_qa/ 包让 HEALTHCHECK 可启动；运行期 -v <项目根>:/app
# 挂卷覆盖 /app，源码、脚本、文档、样例、测试与 .env 均由宿主机项目根提供，
# 镜像不再冗余携带它们。.dockerignore 仍排除 .env/.env.*、IDE/VCS/缓存/本地产物。
COPY marketing_qa/ /app/marketing_qa/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai \
    HOME=/app

# 仓库内无 HTTP server / 无监听端口 / 无路由：MQ_SFTP_PORT 与
# MQ_MODEL_BASE_URL 中的端口都是出站对端端口，故不写 EXPOSE，也不做 -p 映射。
# 健康检查 = PID 1 仍为 marketing_qa + 每条业务线 .batch.<线>.status 心跳未陈旧；
# 不探外部依赖可达性，不依赖镜像内 shell（exec 形式）。
HEALTHCHECK --interval=60s --timeout=20s --start-period=10s --retries=3 \
    CMD ["python3", "-m", "marketing_qa.runtime.healthcheck"]

# 镜像 USER 0:0；运行时由 run.sh 的 --user "${HOST_UID}:${HOST_GID}" 覆盖，
# 非 root 属运行时参数，不写进镜像 config 的覆盖值。
USER 0:0

# 常驻启动同时调度全部启用业务线（MQ_PROFILES 默认 marketing）
CMD ["python3", "-m", "marketing_qa"]
