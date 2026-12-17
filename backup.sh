#!/usr/bin/env bash
# 备份数据库。产物在 backup/，不进 git。
#
# 用法：./backup.sh [输出目录]
#
# ⚠️ 边界（2026-12-08 · docs/29 D-5 拍板 A）：
#   这是**本机备份 = 误删回滚**，**不是灾难恢复**。副本和数据库在同一台机器上，
#   机器丢了备份一起丢；只保留 30 天。要真正的容灾得另配对象存储 / 异地（V2）。
set -euo pipefail

cd "$(dirname "$0")"

OUT_DIR="${1:-backup}"
STAMP=$(date +%Y%m%d-%H%M%S)
FILE="$OUT_DIR/keeper-$STAMP.sql"

mkdir -p "$OUT_DIR"

echo "==> 导出数据库到 $FILE"
docker compose exec -T db pg_dump -U keeper -d keeper --clean --if-exists > "$FILE"

# 顺手清掉 30 天前的旧备份，只留最近的
find "$OUT_DIR" \( -name 'keeper-*.sql' -o -name 'keeper-*.sql.enc' \) -mtime +30 -delete

# 可选对称加密导出：设置 BACKUP_PASSPHRASE 环境变量即用 AES-256-CBC + PBKDF2 加密并删除明文
if [[ -n "${BACKUP_PASSPHRASE:-}" ]]; then
  ENC_FILE="${FILE}.enc"
  openssl enc -aes-256-cbc -pbkdf2 -salt -in "$FILE" -out "$ENC_FILE" -pass env:BACKUP_PASSPHRASE
  rm -f "$FILE"
  SIZE=$(du -h "$ENC_FILE" | cut -f1)
  echo "完成（已加密）：${ENC_FILE}（${SIZE}）"
  echo "解密并恢复：openssl enc -d -aes-256-cbc -pbkdf2 -in ${ENC_FILE} -pass env:BACKUP_PASSPHRASE | docker compose exec -T db psql -U keeper -d keeper"
  exit 0
fi

SIZE=$(du -h "$FILE" | cut -f1)
# 变量名后面紧跟中文标点时必须加花括号：不加的话 bash 会把「（」当成变量名的一部分，
# 报 "FILE（: unbound variable"，备份脚本自己先挂掉。（2026-11-02 实测踩到）
echo "完成：${FILE}（${SIZE}）"
echo "恢复命令：docker compose exec -T db psql -U keeper -d keeper < ${FILE}"
