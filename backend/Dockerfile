# Stage 1：编译并安装 DeepSeek Harness 侧车依赖（仅生产依赖，不含本地 .env）
FROM node:22-slim AS harness-builder

WORKDIR /harness
COPY harness/package.json harness/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY harness/cordis.patch.yml ./
COPY harness/keeper-tools ./keeper-tools
# 构建期预热 Node 22 V8 字节码编译缓存并校验 cordis.patch.yml 合法性，
# 容器首次启动 Harness 直接复用字节码，冷启压至 <0.3s
RUN mkdir -p /harness/.compile-cache && \
    NODE_COMPILE_CACHE=/harness/.compile-cache \
    ./node_modules/.bin/dsh --profile sdk-minimal --patch ./cordis.patch.yml --dump-config >/dev/null

# Stage 2：后端镜像（uv + python 3.13 slim + 精简 Node 运行时 + Harness 插件）
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HARNESS_DIR=/harness

WORKDIR /app

# 仅拷贝精简 Node 二进制与已装好依赖的 /harness，不把 npm 缓存带进生产镜像
COPY --from=harness-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=harness-builder /harness /harness

# 依赖先装，改业务代码不用重装 Python 依赖
COPY backend/pyproject.toml backend/uv.lock ./
RUN pip install --no-cache-dir uv && uv sync --no-install-project --no-dev

COPY backend/ ./
RUN uv sync --no-dev

EXPOSE 8000

# D-20：生产里请求经 Caddy 容器反代，不带这两个参数时 request.client.host 永远是
# Caddy 的容器 IP —— 全站共用一个登录限流桶，任一用户打满 10 次所有人一分钟登不进。
# app 端口只在 compose 内网可达、不对外发布，所以信任全部转发头是安全的。
CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
