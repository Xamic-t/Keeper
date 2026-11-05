#!/usr/bin/env bash
# Harness 依赖安装 / 自检（**不再起服务**）。
#
# 2026-11-06 起 Harness 不是独立容器、没有 Web UI、没有 3080 端口、没有静态 token：
# 主服务 backend/app/services/harness.py 会按登录用户孵化 `dsh --profile sdk`
# 常驻 stdio 子进程；KEEPER_API / KEEPER_ASSISTANT_TOKEN / DEEPSEEK_API_KEY
# 全部由主服务在孵化时注入子进程 env，不落盘、不进 git（docs/40 H1）。
#
# 本脚本只做一件事：把 dsh 装到 harness/node_modules，让主服务的
# harness.dsh_binary() 能找到它。跑完请去起主服务，别在这里等一个网页。
set -euo pipefail

cd "$(dirname "$0")"

# dsh 是 developer preview，版本钉死；别用 latest，插件 API 会变
if [ ! -d node_modules/@deepseek-ai/dsh ]; then
  echo "==> 第一次跑，装依赖（约 600 个包，几分钟）"
  npm install --no-audit --no-fund
else
  echo "==> dsh 已安装，跳过 npm install"
fi

if [ ! -x node_modules/.bin/dsh ]; then
  echo "没找到 node_modules/.bin/dsh，检查 npm install 是否成功" >&2
  exit 1
fi
if [ ! -f cordis.patch.yml ]; then
  echo "缺 cordis.patch.yml，主服务的 harness.available() 会一直返回 false" >&2
  exit 1
fi

echo "==> 自检通过：dsh + cordis.patch.yml 都在"
echo "==> 起主服务即可（../dev.sh）；Harness 进程由主服务按用户自动孵化，不用手动起"
