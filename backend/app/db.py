"""資料庫連線：PostgreSQL（交易資料）＋ MongoDB（使用者行為紀錄）"""
import re
import secrets
import threading
from datetime import datetime, timedelta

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

# ------------------------------------------------------------------
# MongoDB：只放「行為紀錄」，不放訂單。格式和組員一的大量資料相同
# （database/data_generation/gen_behavior.py、NoSQL設計說明.md）。
# 兩個集合都有 $jsonSchema 驗證，必填欄位少一個，整筆就寫不進去：
#   search_log：user_id, session_id, keyword, filters, result_count, searched_at, device
#   view_log  ：user_id, session_id, batch_id, item_id, store_id, category, source, viewed_at, ordered
# 時間一律存 UTC（MongoDB 的慣例），依小時統計時再轉回臺灣時間。
# ------------------------------------------------------------------
mongo = MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=1000)
search_log = mongo[config.MONGO_DB]["search_log"]
view_log = mongo[config.MONGO_DB]["view_log"]

# 工作階段（session_id）：同一個人連續使用算同一段，超過 30 分鐘沒動作，下一個動作就開新的一段。
# 用來串起「搜尋 → 點進品項 → 下單」。存在記憶體裡，後端重開就重新開始算。
SESSION_IDLE = timedelta(minutes=30)
_sessions: dict[int, dict] = {}  # user_id → {"id", "last"（最後動作時間）, "listing"（最近一次列表）}
_lock = threading.Lock()         # API 是多執行緒處理：同一個人同時發兩個請求也不會把工作階段弄亂

_MOBILE = re.compile(r"Mobi|Android|iPhone|iPad|iPod", re.IGNORECASE)


def device_of(user_agent: str | None) -> str:
    """從瀏覽器送來的 User-Agent 判斷是手機還是電腦（device 只能是 mobile／desktop）"""
    return "mobile" if user_agent and _MOBILE.search(user_agent) else "desktop"


def _session(user_id: int, now: datetime) -> dict:
    """目前的工作階段；閒置超過 SESSION_IDLE 就開新的。呼叫前要先拿到 _lock。"""
    s = _sessions.get(user_id)
    if s is None or now - s["last"] > SESSION_IDLE:
        # 生成資料的 session_id 是 S＋7 位數字；後端產生的用 W 開頭，兩邊不會撞號
        s = _sessions[user_id] = {"id": "W" + secrets.token_hex(6), "listing": None}
    s["last"] = now
    return s


def track_listing(user_id: int, now: datetime, keyword: str | None, store_id: int | None,
                  batch_ids: list[int]) -> str:
    """記下這次列表的來源與結果，之後點進品項時用來判斷 view_log 的 source。回傳 session_id。
    有關鍵字 → search；只看某家店 → store_page；其他（首頁、只篩分類或日期）→ home"""
    source = "search" if keyword else "store_page" if store_id is not None else "home"
    with _lock:
        s = _session(user_id, now)
        s["listing"] = {"source": source, "keyword": keyword, "batch_ids": set(batch_ids)}
        return s["id"]


def track_view(user_id: int, now: datetime, batch_id: int) -> tuple[str, str, str | None]:
    """點進品項：回傳 (session_id, source, search_keyword)。
    品項出現在同一個工作階段最近一次的列表裡 → 沿用那個列表的來源；否則當作從首頁點進來。"""
    with _lock:
        s = _session(user_id, now)
        listing = s["listing"]
        if listing and batch_id in listing["batch_ids"]:
            return s["id"], listing["source"], listing["keyword"]
        return s["id"], "home", None


def track_order(user_id: int, now: datetime) -> str:
    """下單也算一個動作（延長工作階段）。回傳 session_id。"""
    with _lock:
        return _session(user_id, now)["id"]


# ------------------------------------------------------------------
# 以下都在 API 回應送出「之後」才執行（BackgroundTasks），而且寫失敗只印警告：
# 行為紀錄晚一點、少一筆都沒關係，但不能拖慢或弄壞搜尋與下單。
# ------------------------------------------------------------------
def log_search(doc: dict):
    """search_log 一筆（只有輸入關鍵字的搜尋才記，keyword 是必填）"""
    try:
        search_log.insert_one(doc)
    except Exception as e:
        print(f"[行為紀錄略過] {e}")


def log_view(doc: dict):
    """view_log 一筆（ordered 先填 false，下單後由 mark_ordered 改成 true）"""
    try:
        view_log.insert_one(doc)
    except Exception as e:
        print(f"[行為紀錄略過] {e}")


def mark_ordered(user_id: int, session_id: str, order_id: int, batch_ids: list[int]):
    """下單成功後：同一個工作階段裡，每個下單的批次「最近一筆還沒下單」的瀏覽 → ordered = true、order_id。
    每個批次只標一筆，和生成資料一樣「有下單的瀏覽」對應一筆訂單明細；
    同一段工作階段裡沒看過這個批次（例如隔了 30 分鐘以上才下單），就不標。"""
    try:
        for batch_id in batch_ids:
            view_log.find_one_and_update(
                {"user_id": user_id, "session_id": session_id, "batch_id": batch_id, "ordered": False},
                {"$set": {"ordered": True, "order_id": order_id}},
                sort=[("viewed_at", -1)])
    except Exception as e:
        print(f"[行為紀錄略過] {e}")
