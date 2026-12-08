"""商家人員：管理「自己被授權的店家」的店家資料、品項、供應批次、訂單、取餐核銷與營運摘要"""
from datetime import date, time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..db import pool
from ..order_service import (STOCK, change_status, default_period, ensure_not_overdue, list_orders,
                             order_window, page)
from ..security import check_manages, require

router = APIRouter(prefix="/merchant", tags=["商家人員"])
merchant = require("商家人員")


class StoreInfoIn(BaseModel):
    """商家只能改店家資料；停用店家由平台營運人員處理"""
    model_config = ConfigDict(str_strip_whitespace=True)  # 只有空白也算沒填
    store_name: str = Field(min_length=1, max_length=50)
    contact: str = Field(min_length=1, max_length=20)
    address: str = Field(min_length=1, max_length=100)


class ItemIn(BaseModel):
    """計畫書 1.3.2：名稱、內容說明、保存或食用提醒都要有，照片可以不放"""
    model_config = ConfigDict(str_strip_whitespace=True)
    category_id: int
    item_name: str = Field(min_length=1, max_length=50)
    description: str = Field(min_length=1, max_length=200)
    reminder: str = Field(min_length=1, max_length=100)
    photo: str | None = Field(default=None, max_length=255)
    status: Literal["上架", "下架"] = "上架"


class BatchIn(BaseModel):
    item_id: int
    supply_date: date
    total_qty: int = Field(gt=0)
    unit_price: int = Field(ge=0)
    member_price: int | None = Field(default=None, ge=0)  # 臺大優惠價；不填 = 這批沒有優惠
    order_deadline: time
    pickup_start: time
    pickup_end: time


class BatchUpdate(BaseModel):
    """只開放改數量、價格、開放／停止。時間要改 → 停止這批再刊登新的一批（避免舊訂單時段對不上）。
    已經有訂單的批次，價格也不能改（計畫書 1.3.4(4)）"""
    total_qty: int = Field(ge=0)
    unit_price: int = Field(ge=0)
    member_price: int | None = Field(default=None, ge=0)
    status: Literal["開放", "停止"]


class PickupIn(BaseModel):
    pickup_code: str = Field(min_length=1, max_length=10)


class ReasonIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=200)


@router.get("/stores", summary="我目前管理的店家")
def my_stores(user: dict = Depends(merchant)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT s.store_id, s.store_name, s.contact, s.address, s.status
            FROM active_manage am JOIN store s ON s.store_id = am.store_id
            WHERE am.user_id = %s ORDER BY s.store_id
        """, [user["user_id"]]).fetchall()


@router.put("/stores/{store_id}", summary="更新所屬店家資料（店名、聯絡方式、取餐地址）")
def update_my_store(store_id: int, body: StoreInfoIn, user: dict = Depends(merchant)):
    # 改地址不影響已刊登的批次：批次刊登時已經存了當時的取餐地址（pickup_address）
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        conn.execute("UPDATE store SET store_name = %s, contact = %s, address = %s WHERE store_id = %s",
                     [body.store_name, body.contact, body.address, store_id])
    return {"ok": True}


# ---------------- 品項 ----------------
@router.get("/stores/{store_id}/items", summary="店家的品項（含已下架）")
def list_items(store_id: int, user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        return conn.execute("""
            SELECT m.*, c.category_name FROM meal_item m
            JOIN category c ON c.category_id = m.category_id
            WHERE m.store_id = %s ORDER BY m.status, m.item_id
        """, [store_id]).fetchall()


@router.post("/stores/{store_id}/items", summary="新增品項")
def create_item(store_id: int, body: ItemIn, user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        return conn.execute("""
            INSERT INTO meal_item (store_id, category_id, item_name, description, reminder, photo, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING item_id
        """, [store_id, body.category_id, body.item_name, body.description, body.reminder,
              body.photo, body.status]).fetchone()


@router.put("/items/{item_id}", summary="修改品項／上架、下架（不刪除；已有交易的品項不能改分類）")
def update_item(item_id: int, body: ItemIn, user: dict = Depends(merchant)):
    with pool.connection() as conn:
        item = conn.execute("SELECT store_id, category_id FROM meal_item WHERE item_id = %s",
                            [item_id]).fetchone()
        if item is None:
            raise HTTPException(404, "找不到這個品項")
        check_manages(conn, user["user_id"], item["store_id"])
        # 計畫書 1.3.6：名稱與說明可以修正，但不得把已有交易的品項改作另一種餐點 → 有訂單之後不能改分類
        if body.category_id != item["category_id"] and conn.execute("""
                SELECT EXISTS (SELECT 1 FROM supply_batch b JOIN contain c ON c.batch_id = b.batch_id
                               WHERE b.item_id = %s) AS traded""", [item_id]).fetchone()["traded"]:
            raise HTTPException(400, "這個品項已經有交易，不能改分類；要賣不同的餐點請新增品項")
        conn.execute("""
            UPDATE meal_item SET category_id = %s, item_name = %s, description = %s,
                                 reminder = %s, photo = %s, status = %s
            WHERE item_id = %s
        """, [body.category_id, body.item_name, body.description, body.reminder, body.photo,
              body.status, item_id])
    return {"ok": True}


# ---------------- 供應批次 ----------------
@router.get("/stores/{store_id}/batches",
            summary="店家的供應批次（含預留＝應備餐數量、已取、剩餘份數；可依日期、取餐時段篩選）")
def list_batches(store_id: int, supply_date: date | None = None, pickup_start: time | None = None,
                 user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        return conn.execute(f"""
            SELECT b.*, m.item_name, st.reserved, st.completed,
                   b.total_qty - st.reserved - st.completed AS available
            FROM supply_batch b
            JOIN meal_item m ON m.item_id = b.item_id
            {STOCK}
            WHERE m.store_id = %(sid)s
              AND (CASE WHEN %(day)s::date IS NULL THEN b.supply_date >= CURRENT_DATE
                        ELSE b.supply_date = %(day)s END)
              AND (%(ps)s::time IS NULL OR b.pickup_start = %(ps)s)
            ORDER BY b.supply_date, b.pickup_start, b.batch_id
        """, {"sid": store_id, "day": supply_date, "ps": pickup_start}).fetchall()


@router.post("/stores/{store_id}/batches", summary="刊登供應批次（取餐地址自動帶店家目前地址）")
def create_batch(store_id: int, body: BatchIn, user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        item = conn.execute("SELECT store_id, status FROM meal_item WHERE item_id = %s",
                            [body.item_id]).fetchone()
        if item is None or item["store_id"] != store_id:
            raise HTTPException(404, "這家店沒有這個品項")
        if item["status"] != "上架":
            raise HTTPException(400, "品項已下架，請先上架再刊登")
        # pickup_address 存「刊登當下」的店家地址（快照）：店家之後搬家，舊訂單地址也不會變
        return conn.execute("""
            INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, member_price,
                                      order_deadline, pickup_start, pickup_end, pickup_address)
            SELECT %s, %s, %s, %s, %s, %s, %s, %s, s.address FROM store s WHERE s.store_id = %s
            RETURNING batch_id
        """, [body.item_id, body.supply_date, body.total_qty, body.unit_price, body.member_price,
              body.order_deadline, body.pickup_start, body.pickup_end, store_id]).fetchone()


@router.put("/batches/{batch_id}", summary="修改批次：數量、價格、開放／停止")
def update_batch(batch_id: int, body: BatchUpdate, user: dict = Depends(merchant)):
    with pool.connection() as conn, conn.transaction():
        # 和下單一樣先鎖住這個批次：改數量、改價格的同時有人下單，也不會算錯
        b = conn.execute("""
            SELECT m.store_id, b.unit_price, b.member_price
            FROM supply_batch b JOIN meal_item m ON m.item_id = b.item_id
            WHERE b.batch_id = %s FOR UPDATE OF b
        """, [batch_id]).fetchone()
        if b is None:
            raise HTTPException(404, "找不到這個批次")
        check_manages(conn, user["user_id"], b["store_id"])
        # 計畫書 1.3.4(4)：批次一旦有訂單（包含之後取消的），單價就固定；要不同價格請另建批次。
        # 和下面算數量一樣，要在拿到鎖「之後」另外查，才看得到別人剛 COMMIT 的訂單
        if (body.unit_price, body.member_price) != (b["unit_price"], b["member_price"]) and conn.execute(
                "SELECT EXISTS (SELECT 1 FROM contain WHERE batch_id = %s) AS ordered",
                [batch_id]).fetchone()["ordered"]:
            raise HTTPException(400, "這個批次已經有訂單，價格不能再改；需要不同價格請另外刊登一批")
        used = conn.execute(f"SELECT st.reserved + st.completed AS used FROM supply_batch b {STOCK} "
                            f"WHERE b.batch_id = %s", [batch_id]).fetchone()["used"]
        if body.total_qty < used:
            raise HTTPException(400, f"已經有 {used} 份被預訂或取走，供應量不能少於 {used}")
        conn.execute("UPDATE supply_batch SET total_qty = %s, unit_price = %s, member_price = %s, "
                     "status = %s WHERE batch_id = %s",
                     [body.total_qty, body.unit_price, body.member_price, body.status, batch_id])
    return {"ok": True}


# ---------------- 訂單 ----------------
@router.get("/stores/{store_id}/orders",
            summary="店家訂單（預設今天取餐的；可依日期、取餐時段、狀態篩選）")
def store_orders(store_id: int, supply_date: date | None = None, pickup_start: time | None = None,
                 status: str | None = None, pg: dict = Depends(page), user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        rows = list_orders(conn, """o.store_id = %(sid)s
                                    AND b.supply_date = COALESCE(%(day)s::date, CURRENT_DATE)
                                    AND (%(ps)s::time IS NULL OR b.pickup_start = %(ps)s)""",
                           {"sid": store_id, "day": supply_date, "ps": pickup_start, "status": status}, **pg)
    for r in rows:
        r.pop("pickup_code")  # 商家看不到取餐碼，要由消費者出示
    return rows


@router.post("/stores/{store_id}/pickup", summary="憑取餐碼完成取餐（只能在取餐時段內）")
def pickup(store_id: int, body: PickupIn, user: dict = Depends(merchant)):
    with pool.connection() as conn, conn.transaction():
        check_manages(conn, user["user_id"], store_id)
        o = order_window(conn, "o.pickup_code = %(code)s AND o.store_id = %(sid)s",
                         {"code": body.pickup_code.strip().upper(), "sid": store_id})
        if o is None:
            raise HTTPException(404, "取餐碼錯誤，或不是這家店的訂單")
        # 計畫書 1.3.3、1.3.5(2)：只有待取餐、而且「取餐開始 ≤ 現在 < 取餐結束」的訂單可以完成。
        # 已經不是待取餐的交給 change_status 回 409（訊息比較準）
        if o["status"] == "待取餐" and o["now"] < o["pickup_from"]:
            raise HTTPException(400, f"還沒到取餐時間（{o['pickup_from']:%m/%d %H:%M} 開始），不能完成取餐")
        ensure_not_overdue(o)
        change_status(conn, o["order_id"], "已完成", user["user_id"])
    return {"ok": True, "order_id": o["order_id"], "message": "取餐完成"}


@router.post("/orders/{order_id}/cancel", summary="商家取消訂單（需填原因；取餐結束前）")
def merchant_cancel(order_id: int, body: ReasonIn, user: dict = Depends(merchant)):
    with pool.connection() as conn, conn.transaction():
        o = order_window(conn, "o.order_id = %(oid)s", {"oid": order_id})
        if o is None:
            raise HTTPException(404, "找不到這張訂單")
        check_manages(conn, user["user_id"], o["store_id"])
        ensure_not_overdue(o)  # 取餐結束後沒來拿 → 由系統記為逾時未取，不是商家取消
        change_status(conn, order_id, "商家取消", user["user_id"], body.reason)
    return {"ok": True}


# ---------------- 營運摘要 ----------------
# 計畫書 1.4 商家人員(3)：指定期間各品項的供應量、完成取餐量、取消量、逾時未取量及完成訂單金額；
# 金額只算「已完成」的訂單。期間以批次的供應日期（＝取餐日期）計算。
# 先把每個批次的訂單彙總成一列（s），再依品項加總，供應量才不會因為 JOIN 訂單而重複計算
SUMMARY_SQL = """
    WITH b AS (
        SELECT b.batch_id, b.item_id, b.total_qty
        FROM supply_batch b JOIN meal_item m ON m.item_id = b.item_id
        WHERE m.store_id = %(sid)s AND b.supply_date BETWEEN %(df)s AND %(dt)s
    ), s AS (
        SELECT c.batch_id,
               SUM(c.quantity) FILTER (WHERE o.status = '已完成')                    AS completed_qty,
               SUM(c.quantity) FILTER (WHERE o.status = '待取餐')                    AS pending_qty,
               SUM(c.quantity) FILTER (WHERE o.status IN ('消費者取消', '商家取消'))  AS cancelled_qty,
               SUM(c.quantity) FILTER (WHERE o.status = '逾時未取')                  AS expired_qty,
               SUM(c.quantity * c.deal_price) FILTER (WHERE o.status = '已完成')     AS revenue
        FROM contain c JOIN orders o ON o.order_id = c.order_id
        WHERE c.batch_id IN (SELECT batch_id FROM b)
        GROUP BY c.batch_id
    )
    SELECT m.item_id, m.item_name,
           count(*)::int                             AS batches,
           SUM(b.total_qty)::int                     AS supplied_qty,
           COALESCE(SUM(s.completed_qty), 0)::int    AS completed_qty,
           COALESCE(SUM(s.pending_qty), 0)::int      AS pending_qty,
           COALESCE(SUM(s.cancelled_qty), 0)::int    AS cancelled_qty,
           COALESCE(SUM(s.expired_qty), 0)::int      AS expired_qty,
           COALESCE(SUM(s.revenue), 0)::bigint       AS revenue
    FROM b
    JOIN meal_item m ON m.item_id = b.item_id
    LEFT JOIN s ON s.batch_id = b.batch_id
    GROUP BY m.item_id, m.item_name
    ORDER BY m.item_id
"""
SUMMARY_FIELDS = ("batches", "supplied_qty", "completed_qty", "pending_qty", "cancelled_qty",
                  "expired_qty", "revenue")


@router.get("/stores/{store_id}/summary",
            summary="營運摘要：指定期間各品項的供應量、完成取餐量、取消量、逾時未取量與營收（預設近 7 天）")
def store_summary(store_id: int, date_from: date | None = None, date_to: date | None = None,
                  user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        date_from, date_to = default_period(conn, date_from, date_to)
        items = conn.execute(SUMMARY_SQL, {"sid": store_id, "df": date_from, "dt": date_to}).fetchall()
    return {"date_from": date_from, "date_to": date_to, "items": items,
            "total": {k: sum(r[k] for r in items) for k in SUMMARY_FIELDS}}
