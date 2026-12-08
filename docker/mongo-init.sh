#!/usr/bin/env bash
# MongoDB 容器「第一次」啟動時，由官方映像檔自動執行（資料 volume 是空的才會跑）。
# 要重新匯入：docker compose down -v，再 docker compose up
#   DATASET=small（預設）→ 不匯入：使用者操作網站時，後端會自己寫入搜尋、瀏覽紀錄
#   DATASET=big          → 還原 database/backup/foodsave_mongo.archive.gz，再用 shift_dates.js 把日期移到今天
# 官方映像檔用 source 執行這個檔：整段包在 ( ) 裡，set -e 和 exit 才不會影響到它。
(
set -euo pipefail
DIR=${DB_FILES:-/database}             # database/ 資料夾在容器裡的位置（docker-compose.yml 掛進來的）
DB=${MONGO_INITDB_DATABASE:-ntu_food}

case "${DATASET:-small}" in
small)
    echo "[init] MongoDB：少量資料模式，不匯入行為紀錄"
    ;;
big)
    echo "[init] MongoDB：還原行為紀錄（約 1～3 分鐘）"
    # 備份裡的資料庫叫 foodsave，還原成 $DB
    mongorestore --gzip --archive="$DIR/backup/foodsave_mongo.archive.gz" \
        --nsFrom='foodsave.*' --nsTo="$DB.*" --drop
    mongosh --quiet "$DB" "$DIR/shift_dates.js"   # 和 PostgreSQL 一起移到今天
    ;;
*)
    echo "[init] DATASET 只能是 small 或 big，現在是「${DATASET}」" >&2
    exit 1
    ;;
esac
echo "[init] MongoDB 資料準備完成"
)
