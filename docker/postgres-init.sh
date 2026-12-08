#!/usr/bin/env bash
# PostgreSQL 容器「第一次」啟動時，由官方映像檔自動執行（資料 volume 是空的才會跑）。
# 要重新匯入：docker compose down -v，再 docker compose up
#   DATASET=small（預設）→ database/schema.sql + seed_small.sql（少量測試資料）
#   DATASET=big          → 還原 database/backup/foodsave.backup，再用 shift_dates.sql 把日期移到今天
# 整段包在 ( ) 裡：官方映像檔有時用 source 執行這個檔，這樣 set -e 和 exit 不會影響到它。
(
set -euo pipefail
export PGTZ=Asia/Taipei              # CURRENT_DATE、now() 用臺灣時間：seed 的「今天」和日期平移都靠它
DIR=${DB_FILES:-/database}           # database/ 資料夾在容器裡的位置（docker-compose.yml 掛進來的）
psql=(psql -v ON_ERROR_STOP=1 --no-psqlrc -U "$POSTGRES_USER" -d "$POSTGRES_DB")

case "${DATASET:-small}" in
small)
    echo "[init] PostgreSQL：建立少量測試資料"
    "${psql[@]}" -f "$DIR/schema.sql"
    "${psql[@]}" -f "$DIR/seed_small.sql"
    ;;
big)
    echo "[init] PostgreSQL：還原大量資料（約 1～3 分鐘）"
    pg_restore --no-owner --no-acl --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$DIR/backup/foodsave.backup"
    "${psql[@]}" -c "CREATE EXTENSION IF NOT EXISTS pgcrypto"   # 後端登入要用，備份裡沒有
    "${psql[@]}" -f "$DIR/shift_dates.sql"                       # 把資料的「今天」移到今天
    "${psql[@]}" -c "VACUUM ANALYZE"                             # 平移改過每一筆資料：清掉舊版本、更新統計
    ;;
*)
    echo "[init] DATASET 只能是 small 或 big，現在是「${DATASET}」" >&2
    exit 1
    ;;
esac
echo "[init] PostgreSQL 資料準備完成"
)
