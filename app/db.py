"""資料庫連線：PostgreSQL（交易資料）＋ MongoDB（使用者行為紀錄）"""
from datetime import datetime, timezone

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pymongo import MongoClient

from . import config

# PostgreSQL 連線池：所有請求共用最多 10 條連線，不用每次重新連線
#   autocommit=True → 沒包在 `with conn.transaction():` 裡的單一 SQL 會自動提交；
#                     需要「一起成功、一起失敗」的多個 SQL，一律包在 `with conn.transaction():` 裡
#   timezone       → 資料表用不含時區的 timestamp，統一用臺灣時間，取餐時間才不會差 8 小時
pool = ConnectionPool(
    config.DATABASE_URL,
    min_size=1,
    max_size=10,
    open=False,  # 後端啟動時（main.py）才真的連線
    kwargs={"autocommit": True, "row_factory": dict_row, "options": "-c timezone=Asia/Taipei"},
)

# MongoDB：只放「行為紀錄」（搜尋、瀏覽），不放訂單
mongo = MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=1000)
behavior_logs = mongo[config.MONGO_DB]["behavior_logs"]


def log_event(event_type: str, user_id: int, **fields):
    """寫一筆行為紀錄到 MongoDB。
    在 API 回應送出「之後」才執行（BackgroundTasks），而且寫失敗只印警告：
    行為紀錄晚一點、少一筆都沒關係，但不能拖慢或弄壞下單。"""
    doc = {"type": event_type, "user_id": user_id, "ts": datetime.now(timezone.utc), **fields}
    try:
        behavior_logs.insert_one(doc)
    except Exception as e:
        print(f"[行為紀錄略過] {e}")
