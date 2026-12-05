"""訂單核心：下單、狀態變更、逾時處理、訂單查詢。
系統的「交易管理」與「併行控制」都集中在這個檔案，報告可以直接引用這裡的 SQL。"""
import secrets
import threading
import time
from datetime import date, timedelta

import psycopg
from fastapi import HTTPException, Query

from . import config
from .db import pool

# ------------------------------------------------------------------
# 剩餘份數 = 供應量 − 待取餐（預留）− 已完成（組員一定的規則）
# 取消、逾時的訂單不算進去 → 狀態一改，份數就自動「還回去」，不需要另外加回庫存。
# 用法：FROM supply_batch b ... {STOCK}，之後就能用 st.reserved、st.completed
# ------------------------------------------------------------------
STOCK = """
    LEFT JOIN LATERAL (
        SELECT COALESCE(SUM(c.quantity) FILTER (WHERE o.status = '待取餐'), 0) AS reserved,
               COALESCE(SUM(c.quantity) FILTER (WHERE o.status = '已完成'), 0) AS completed
        FROM contain c JOIN orders o ON o.order_id = c.order_id
        WHERE c.batch_id = b.batch_id
    ) st ON true
"""

CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 取餐碼用的字元（去掉容易看錯的 0 O 1 I）


# ==================================================================
# 下單：一個交易完成「鎖庫存 → 檢查 → 寫訂單、明細、狀態歷史」
# ==================================================================
def place_order(user_id: int, items: list[tuple[int, int]]) -> dict:
    """items = [(batch_id, quantity), ...]。
    整段包在一個交易裡：中途任何一步 raise → 全部 ROLLBACK，資料庫不會留下半張訂單。"""
    want: dict[int, int] = {}
    for batch_id, qty in items:  # 同一批次出現兩次就合併
        want[batch_id] = want.get(batch_id, 0) + qty
    if not want:
        raise HTTPException(400, "訂單至少要有一個品項")
    batch_ids = sorted(want)

    with pool.connection() as conn, conn.transaction():
        # ① 鎖住要買的批次（FOR UPDATE）：別人要買同一批次，必須等我 COMMIT/ROLLBACK 才能繼續。
        #    依 batch_id 排序上鎖：兩張訂單買到相同批次時上鎖順序一致，不會互相卡死（死結）。
        batches = conn.execute("""
            SELECT b.batch_id, b.total_qty, b.unit_price, b.member_price, b.status,
                   m.item_name, m.store_id, m.status AS item_status, s.status AS store_status,
                   b.supply_date + b.order_deadline <= LOCALTIMESTAMP AS closed
            FROM supply_batch b
            JOIN meal_item m ON m.item_id = b.item_id
            JOIN store s ON s.store_id = m.store_id
            WHERE b.batch_id = ANY(%s)
            ORDER BY b.batch_id
            FOR UPDATE OF b
        """, [batch_ids]).fetchall()
        if config.DEMO_LOCK_DELAY:  # 展示用：拿到鎖後故意停一下，讓另一個前端看得到「在排隊」
            time.sleep(config.DEMO_LOCK_DELAY)

        # ② 檢查批次是否可以訂
        if len(batches) != len(batch_ids):
            raise HTTPException(404, "有餐點不存在")
        if len({b["store_id"] for b in batches}) > 1:
            raise HTTPException(400, "一張訂單只能訂同一家店的餐點")
        for b in batches:
            if b["status"] != "開放" or b["item_status"] != "上架" or b["store_status"] != "營運中":
                raise HTTPException(400, f"「{b['item_name']}」目前不開放預訂")
            if b["closed"]:
                raise HTTPException(400, f"「{b['item_name']}」已經超過預訂截止時間")

        # ③ 拿到鎖「之後」另外用一個 SQL 算剩餘量。
        #    一定要和 ① 分開：READ COMMITTED 下每個 SQL 開始時才拍快照，
        #    分開才看得到前一個人剛 COMMIT 的訂單（寫在 ① 裡會用到舊快照 → 超賣）。
        left = {r["batch_id"]: r["available"] for r in conn.execute(f"""
            SELECT b.batch_id, b.total_qty - st.reserved - st.completed AS available
            FROM supply_batch b {STOCK}
            WHERE b.batch_id = ANY(%s)
        """, [batch_ids])}
        for b in batches:
            if want[b["batch_id"]] > left[b["batch_id"]]:
                raise HTTPException(409, f"「{b['item_name']}」只剩 {left[b['batch_id']]} 份")

        # ④ 成交價：下單時已驗證的臺大師生、且這批有優惠價 → 優惠價；其他 → 原價
        #    （規則和組員一的 trigger 相同；算錯會被 trigger 擋下）
        is_member = conn.execute(
            "SELECT 1 FROM ntu_member WHERE user_id = %s AND verified_at <= now()",
            [user_id]).fetchone() is not None

        # ⑤ 新增訂單（「不能向自己管理的店下單」由 trigger 檢查）
        order = _insert_order(conn, user_id, batches[0]["store_id"])

        # ⑥ 新增明細（同店、同取餐時段、成交價 → trigger 會再檢查一次）
        total = 0
        for b in batches:
            qty = want[b["batch_id"]]
            price = b["member_price"] if is_member and b["member_price"] is not None else b["unit_price"]
            conn.execute("INSERT INTO contain (order_id, batch_id, quantity, deal_price) "
                         "VALUES (%s, %s, %s, %s)", [order["order_id"], b["batch_id"], qty, price])
            total += price * qty

        # ⑦ 狀態歷史第一筆：待取餐（操作人 = 消費者本人）
        conn.execute("INSERT INTO status_log (order_id, seq_no, operator_id, status) "
                     "VALUES (%s, 1, %s, '待取餐')", [order["order_id"], user_id])

    # 走出 with 區塊且沒有錯誤 → COMMIT，鎖在這一刻才放開
    return {"order_id": order["order_id"], "pickup_code": order["pickup_code"], "total": total}


def _insert_order(conn, user_id: int, store_id: int) -> dict:
    """新增訂單並產生取餐碼。取餐碼撞號（機率很低）就換一組重試。
    內層 conn.transaction() 是 SAVEPOINT：撞號只退回這一步，不會讓整張訂單作廢。"""
    for _ in range(5):
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(6))
        try:
            with conn.transaction():
                return conn.execute(
                    "INSERT INTO orders (user_id, store_id, pickup_code) VALUES (%s, %s, %s) "
                    "RETURNING order_id, pickup_code", [user_id, store_id, code]).fetchone()
        except psycopg.errors.UniqueViolation as e:
            if e.diag.constraint_name != "orders_pickup_code_key":
                raise
    raise HTTPException(500, "取餐碼產生失敗，請再試一次")


# ==================================================================
# 訂單的取餐時段：取消、完成取餐之前都要看「現在」落在時段的哪裡
# ==================================================================
# 同一張訂單的明細都是同一個取餐時段（trigger 保證），所以取 MIN 就是這張訂單的時段。
# now = LOCALTIMESTAMP（交易開始的臺灣時間），和逾時處理用同一個時鐘
ORDER_WINDOW_SQL = """
    SELECT o.order_id, o.user_id, o.store_id, o.status,
           MIN(b.supply_date + b.pickup_start) AS pickup_from,
           MIN(b.supply_date + b.pickup_end)   AS pickup_to,
           LOCALTIMESTAMP AS now
    FROM orders o
    JOIN contain c      ON c.order_id = o.order_id
    JOIN supply_batch b ON b.batch_id = c.batch_id
    WHERE {where}
    GROUP BY o.order_id
"""


def order_window(conn, where: str, params: dict) -> dict | None:
    """where 只能放程式裡寫死的條件（例如 "o.order_id = %(oid)s"），使用者輸入一律走 params"""
    return conn.execute(ORDER_WINDOW_SQL.format(where=where), params).fetchone()


def ensure_not_overdue(o: dict):
    """計畫書 1.3.5(3)：到了取餐結束時間還沒完成的訂單，由系統標記為「逾時未取」。
    逾時處理每隔一段時間才跑一次（預設 60 秒），在這段空檔裡不讓商家、平台完成或取消，
    否則沒來取餐的訂單會被記成「商家取消」或「已完成」。已經不是待取餐的交給 change_status 回 409"""
    if o["status"] == "待取餐" and o["now"] >= o["pickup_to"]:
        raise HTTPException(400, f"已超過取餐時間（{o['pickup_to']:%m/%d %H:%M} 結束），"
                                 "這張訂單會由系統改為逾時未取")


# ==================================================================
# 狀態變更：待取餐 → 已完成／消費者取消／商家取消
# ==================================================================
def change_status(conn, order_id: int, new_status: str, operator_id: int, reason: str | None = None):
    """改 orders.status ＋ 新增一筆 status_log。呼叫端必須已經在 `with conn.transaction():` 裡。

    併行控制：UPDATE ... WHERE status = '待取餐' 是「有條件的更新」。
    商家按「完成」、消費者按「取消」、系統判「逾時」若同時發生，資料庫讓其中一個先做；
    其他人等前者 COMMIT 後重新檢查條件，發現已經不是待取餐 → 更新 0 筆 → 回 409。"""
    updated = conn.execute(
        "UPDATE orders SET status = %s WHERE order_id = %s AND status = '待取餐' RETURNING order_id",
        [new_status, order_id]).fetchone()
    if updated is None:
        raise HTTPException(409, "這張訂單已經不是「待取餐」（可能剛被其他人處理過）")
    conn.execute("""
        INSERT INTO status_log (order_id, seq_no, operator_id, status, reason, pickup_time)
        SELECT %(oid)s, COALESCE(MAX(seq_no), 0) + 1, %(op)s, %(st)s, %(reason)s,
               CASE WHEN %(done)s THEN LOCALTIMESTAMP END
        FROM status_log WHERE order_id = %(oid)s
    """, {"oid": order_id, "op": operator_id, "st": new_status, "reason": reason,
          "done": new_status == "已完成"})


# ==================================================================
# 逾時未取：系統自動處理（status_log.operator_id = NULL）
# 計畫書 1.3.3、1.3.5：取餐時間要「≥ 取餐開始、< 取餐結束」，所以一到取餐結束時間就算逾時
# ==================================================================
EXPIRE_SQL = """
    WITH expired AS (
        UPDATE orders o SET status = '逾時未取'
        WHERE o.status = '待取餐'
          AND EXISTS (SELECT 1 FROM contain c JOIN supply_batch b ON b.batch_id = c.batch_id
                      WHERE c.order_id = o.order_id
                        AND b.supply_date + b.pickup_end <= LOCALTIMESTAMP)
        RETURNING o.order_id
    )
    INSERT INTO status_log (order_id, seq_no, operator_id, status)
    SELECT e.order_id,
           (SELECT COALESCE(MAX(s.seq_no), 0) + 1 FROM status_log s WHERE s.order_id = e.order_id),
           NULL::bigint,  -- NULL = 系統自動處理
           '逾時未取'
    FROM expired e
"""


def expire_overdue_orders() -> int:
    """把「取餐時間已過還沒取」的訂單改成逾時未取。單一 SQL，本身就是一個交易。
    和 change_status 一樣用 WHERE status = '待取餐'，不會蓋掉商家剛按的「已完成」。"""
    with pool.connection() as conn:
        return conn.execute(EXPIRE_SQL).rowcount


def start_expire_job():
    """後端啟動時開一個背景執行緒，每隔 EXPIRE_CHECK_SECONDS 秒跑一次逾時處理"""
    def loop():
        while True:
            try:
                n = expire_overdue_orders()
                if n:
                    print(f"[逾時處理] {n} 筆訂單改為「逾時未取」")
            except Exception as e:
                print(f"[逾時處理失敗] {e}")
            time.sleep(config.EXPIRE_CHECK_SECONDS)
    threading.Thread(target=loop, daemon=True).start()


# ==================================================================
# 訂單查詢（消費者「我的訂單」、商家「店家訂單」、訂單詳細共用）
# ==================================================================
ORDER_LIST_SQL = """
    SELECT o.order_id, o.user_id, u.user_name, o.store_id, s.store_name,
           o.order_time, o.pickup_code, o.status,
           MIN(b.supply_date) AS supply_date, MIN(b.pickup_start) AS pickup_start,
           MIN(b.pickup_end) AS pickup_end, MIN(b.pickup_address) AS pickup_address,
           SUM(c.quantity * c.deal_price) AS total,
           json_agg(json_build_object('batch_id', c.batch_id, 'item_name', m.item_name,
                                      'quantity', c.quantity, 'deal_price', c.deal_price)
                    ORDER BY c.batch_id) AS items
    FROM orders o
    JOIN users u        ON u.user_id = o.user_id
    JOIN store s        ON s.store_id = o.store_id
    JOIN contain c      ON c.order_id = o.order_id
    JOIN supply_batch b ON b.batch_id = c.batch_id
    JOIN meal_item m    ON m.item_id = b.item_id
    WHERE {where} AND (%(status)s::text IS NULL OR o.status = %(status)s)
    GROUP BY o.order_id, u.user_name, s.store_name
    ORDER BY o.order_time DESC, o.order_id DESC
    LIMIT %(limit)s OFFSET %(offset)s
"""


def page(limit: int = Query(200, ge=1, le=500, description="一次最多幾筆（依下單時間新到舊）"),
         offset: int = Query(0, ge=0, description="跳過前面幾筆。拿到的筆數等於 limit 時可能還有，"
                                                  "offset 加上 limit 再查一次就是下一頁")) -> dict:
    """訂單列表的分頁參數：Depends(page) → {"limit": …, "offset": …}，再傳給 list_orders(**pg)"""
    return {"limit": limit, "offset": offset}


def list_orders(conn, where: str, params: dict, limit: int = 200, offset: int = 0) -> list[dict]:
    """where 只能放程式裡寫死的條件（例如 "o.user_id = %(uid)s"），使用者輸入一律走 params。
    依下單時間新到舊，一次最多 limit 筆；回傳筆數等於 limit 時，可能還有，用 offset 拿下一頁"""
    return conn.execute(ORDER_LIST_SQL.format(where=where),
                        {"status": None, **params, "limit": limit, "offset": offset}).fetchall()


# 依「取餐日期」範圍篩選訂單：同一張訂單的明細都是同一個取餐時段（trigger 保證），篩明細就等於篩訂單。
# 搭配 list_orders 使用，params 要有 df、dt（None = 不限）
DATE_RANGE = """ AND (%(df)s::date IS NULL OR b.supply_date >= %(df)s)
                 AND (%(dt)s::date IS NULL OR b.supply_date <= %(dt)s)"""


def check_date_range(date_from: date | None, date_to: date | None):
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(400, "開始日期不能晚於結束日期")


def default_period(conn, date_from: date | None, date_to: date | None, days: int = 7) -> tuple[date, date]:
    """營運摘要、平台概況的期間：沒指定 → 到今天為止的 7 天。
    「今天」用資料庫的日期（臺灣時間），和其他查詢的 CURRENT_DATE 一致"""
    if date_to is None:
        date_to = conn.execute("SELECT CURRENT_DATE AS today").fetchone()["today"]
    if date_from is None:
        date_from = date_to - timedelta(days=days - 1)
    check_date_range(date_from, date_to)
    return date_from, date_to


def order_detail(conn, order_id: int) -> dict | None:
    rows = list_orders(conn, "o.order_id = %(oid)s", {"oid": order_id})
    if not rows:
        return None
    order = rows[0]
    order["history"] = conn.execute("""
        SELECT l.seq_no, l.status, l.change_time, l.reason, l.pickup_time,
               COALESCE(u.user_name, '系統') AS operator
        FROM status_log l LEFT JOIN users u ON u.user_id = l.operator_id
        WHERE l.order_id = %s
        ORDER BY l.seq_no
    """, [order_id]).fetchall()
    return order
