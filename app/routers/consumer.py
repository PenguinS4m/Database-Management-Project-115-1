"""消費者：瀏覽／搜尋剩食、下單、我的訂單、取消訂單"""
from datetime import date

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import log_event, pool
from ..order_service import STOCK, change_status, list_orders, order_detail, place_order
from ..security import current_user, require

router = APIRouter(tags=["消費者"])
consumer = require("消費者")

# 「目前可以訂」的批次：批次開放、品項上架、店家營運中、還沒過預訂截止
BATCH_SQL = f"""
    SELECT b.batch_id, m.item_id, m.item_name, m.description, m.reminder, m.photo,
           c.category_id, c.category_name, s.store_id, s.store_name,
           b.supply_date, b.order_deadline, b.pickup_start, b.pickup_end, b.pickup_address,
           b.unit_price, b.member_price, b.total_qty,
           b.total_qty - st.reserved - st.completed AS available
    FROM supply_batch b
    JOIN meal_item m ON m.item_id = b.item_id
    JOIN category c  ON c.category_id = m.category_id
    JOIN store s     ON s.store_id = m.store_id
    {STOCK}
    WHERE b.status = '開放' AND m.status = '上架' AND s.status = '營運中'
      AND b.supply_date + b.order_deadline > LOCALTIMESTAMP
"""


class OrderItem(BaseModel):
    batch_id: int
    quantity: int = Field(gt=0, le=20)


class OrderIn(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


@router.get("/categories", summary="餐點分類列表")
def categories(user: dict = Depends(current_user)):
    with pool.connection() as conn:
        return conn.execute("SELECT category_id, category_name FROM category ORDER BY category_id").fetchall()


@router.get("/stores", summary="營運中的店家")
def stores(user: dict = Depends(current_user)):
    with pool.connection() as conn:
        return conn.execute("SELECT store_id, store_name, contact, address FROM store "
                            "WHERE status = '營運中' ORDER BY store_id").fetchall()


@router.get("/batches", summary="瀏覽／搜尋目前可訂的剩食（含剩餘份數、原價與臺大價）")
def search_batches(bg: BackgroundTasks, keyword: str | None = None, category_id: int | None = None,
                   store_id: int | None = None, supply_date: date | None = None,
                   user: dict = Depends(current_user)):
    keyword = keyword.strip() if keyword and keyword.strip() else None
    with pool.connection() as conn:
        rows = conn.execute(BATCH_SQL + """
              AND (%(kw)s::text IS NULL OR m.item_name ILIKE '%%' || %(kw)s || '%%'
                                        OR s.store_name ILIKE '%%' || %(kw)s || '%%')
              AND (%(cat)s::bigint IS NULL OR m.category_id = %(cat)s)
              AND (%(store)s::bigint IS NULL OR s.store_id = %(store)s)
              AND (%(day)s::date IS NULL OR b.supply_date = %(day)s)
            ORDER BY b.supply_date, b.order_deadline, b.batch_id
        """, {"kw": keyword, "cat": category_id, "store": store_id, "day": supply_date}).fetchall()
    # 回應送出後才寫 MongoDB，不拖慢搜尋
    bg.add_task(log_event, "search", user["user_id"], keyword=keyword, category_id=category_id,
                store_id=store_id, result_count=len(rows))
    return rows


@router.get("/batches/{batch_id}", summary="餐點詳細資訊（會記錄瀏覽行為）")
def batch_detail(batch_id: int, bg: BackgroundTasks, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        row = conn.execute(BATCH_SQL + " AND b.batch_id = %s", [batch_id]).fetchone()
    if row is None:
        raise HTTPException(404, "這個餐點不存在、已截止或已下架")
    bg.add_task(log_event, "view", user["user_id"], batch_id=batch_id, item_id=row["item_id"],
                store_id=row["store_id"], category_id=row["category_id"])
    return row


@router.post("/orders", summary="下單（交易＋防超賣）")
def create_order(body: OrderIn, user: dict = Depends(consumer)):
    return place_order(user["user_id"], [(i.batch_id, i.quantity) for i in body.items])


@router.get("/orders/mine", summary="我的訂單（可用 status 篩選）")
def my_orders(status: str | None = None, user: dict = Depends(consumer)):
    with pool.connection() as conn:
        return list_orders(conn, "o.user_id = %(uid)s", {"uid": user["user_id"], "status": status})


@router.get("/orders/{order_id}", summary="訂單詳細（含狀態歷史）")
def get_order(order_id: int, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        order = order_detail(conn, order_id)
        if order is None:
            raise HTTPException(404, "找不到這張訂單")
        is_owner = order["user_id"] == user["user_id"]
        is_staff = conn.execute("SELECT 1 FROM active_manage WHERE user_id = %s AND store_id = %s",
                                [user["user_id"], order["store_id"]]).fetchone() is not None
    if not (is_owner or is_staff or "平台營運人員" in user["roles"]):
        raise HTTPException(404, "找不到這張訂單")
    if not is_owner:
        order.pop("pickup_code")  # 取餐碼只給消費者本人看，商家要靠消費者出示
    return order


@router.post("/orders/{order_id}/cancel", summary="消費者取消訂單（預訂截止前）")
def cancel_order(order_id: int, body: ReasonIn, user: dict = Depends(consumer)):
    with pool.connection() as conn, conn.transaction():
        o = conn.execute("""
            SELECT o.user_id, bool_or(b.supply_date + b.order_deadline <= LOCALTIMESTAMP) AS closed
            FROM orders o
            JOIN contain c      ON c.order_id = o.order_id
            JOIN supply_batch b ON b.batch_id = c.batch_id
            WHERE o.order_id = %s
            GROUP BY o.user_id
        """, [order_id]).fetchone()
        if o is None or o["user_id"] != user["user_id"]:
            raise HTTPException(404, "找不到這張訂單")
        if o["closed"]:
            raise HTTPException(400, "已超過預訂截止時間，不能取消；有問題請聯絡店家")
        change_status(conn, order_id, "消費者取消", user["user_id"], body.reason)
    return {"ok": True, "message": "已取消，份數已釋出給其他人"}
