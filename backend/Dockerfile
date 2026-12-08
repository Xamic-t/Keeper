# 后端镜像：uv + python 3.13 slim
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# 依赖先装，改代码不用重装依赖
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv && uv sync --no-install-project --no-dev

COPY . .
RUN uv sync --no-dev

EXPOSE 8000

# D-20：生产里请求经 Caddy 容器反代，不带这两个参数时 request.client.host 永远是
# Caddy 的容器 IP —— 全站共用一个登录限流桶，任一用户打满 10 次所有人一分钟登不进。
# app 端口只在 compose 内网可达、不对外发布，所以信任全部转发头是安全的。
CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
