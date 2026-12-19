#!/usr/bin/env bash
# 一键部署：拉代码 → 建镜像 → 起容器 → 跑迁移 → 初始化知识库 → 健康检查。
#
# 用法：
#   ./deploy.sh          # 正常部署
#   ./deploy.sh --build  # 强制重建镜像
#
# 前置：.env 已填好（cp .env.example .env），域名已备案并改进 Caddyfile。
set -euo pipefail

cd "$(dirname "$0")"

echo "==> 检查 .env"
if [ ! -f .env ]; then
  echo "缺少 .env。先执行：cp .env.example .env 并填好必填项" >&2
  exit 1
fi

echo "==> 构建并启动容器"
if [ "${1:-}" = "--build" ]; then
  docker compose build --pull
fi
docker compose up -d db
docker compose up -d --build app scheduler web

echo "==> 等待数据库就绪"
for _ in $(seq 1 30); do
  if docker compose exec -T db pg_isready -U keeper -d keeper >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

echo "==> 跑数据库迁移"
docker compose exec -T app uv run --no-sync alembic upgrade head

echo "==> 幂等同步内置礼赠知识库（catalog_chunks）"
docker compose exec -T app uv run --no-sync python scripts/seed_catalog.py

echo "==> 容器内健康检查（避免 Caddy 开启 HTTPS 后 HTTP 308 误判）"
healthy=0
for _ in $(seq 1 20); do
  if docker compose exec -T app uv run --no-sync python -c \
    "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=5); assert r.status == 200" \
    >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 2
done
if [ "$healthy" != "1" ]; then
  echo "健康检查没通过，看日志：docker compose logs -f app web" >&2
  exit 1
fi

echo "==> 检查 scheduler 与 web 是否在跑"
for svc in scheduler web; do
  if ! docker compose ps --status running --services | grep -qx "$svc"; then
    echo "$svc 没起来。看日志：docker compose logs -f $svc" >&2
    exit 1
  fi
done
echo "部署完成：API（含 Harness）+ scheduler + web 都在运行。"
