#!/bin/sh
# 首次初始化：建应用连接用的普通角色 keeper_app（不是库 owner，RLS 才会生效）。
# 幂等：角色已存在就跳过。
set -e

if [ -z "${APP_DB_PASSWORD:-}" ]; then
  echo "APP_DB_PASSWORD 没设置，跳过建角色" >&2
  exit 0
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$APP_DB_PASSWORD" \
  -v POSTGRES_DB="$POSTGRES_DB" <<'EOSQL'
SELECT format('CREATE ROLE keeper_app LOGIN PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'keeper_app')
\gexec

GRANT CONNECT ON DATABASE :"POSTGRES_DB" TO keeper_app;
GRANT USAGE ON SCHEMA public TO keeper_app;
EOSQL

echo "keeper_app 角色就绪"

# D-9：测试库与开发库隔离。pytest 连 keeper_test，e2e 与开发库互不串扰。
# 只在首次初始化时建；已存在则跳过。
if ! psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -tAc "SELECT 1 FROM pg_database WHERE datname='keeper_test'" | grep -q 1; then
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -c "CREATE DATABASE keeper_test OWNER $POSTGRES_USER"
fi
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -c "GRANT CONNECT ON DATABASE keeper_test TO keeper_app"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname keeper_test \
  -c "GRANT USAGE ON SCHEMA public TO keeper_app"

echo "keeper_test 就绪（pytest 专用）"
