"""消費者：瀏覽／搜尋剩食、下單、我的訂單、取消訂單"""
from datetime import date, datetime, time, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..db import (device_of, log_search, log_view, mark_ordered, pool, track_listing, track_order,
                  track_view)
from ..order_service import (DATE_RANGE, STOCK, change_status, check_date_range, list_orders,
                             order_detail, order_window, page, place_order)
from ..security import current_user, require

router = APIRouter(tags=["消費者"])
consumer = require("消費者")

# 這個人「要付的價格」：已驗證的臺大師生、且這批有臺大價 → 臺大價；其他 → 原價（和下單算成交價的規則相同）
MY_PRICE = "(CASE WHEN me.member AND b.member_price IS NOT NULL THEN b.member_price ELSE b.unit_price END)"

# 「目前可以訂」的批次：批次開放、品項上架、店家營運中、還沒過預訂截止。參數 uid = 目前登入的人
BATCH_SQL = f"""
    SELECT b.batch_id, m.item_id, m.item_name, m.description, m.reminder, m.photo,
           c.category_id, c.category_name, s.store_id, s.store_name,
           b.supply_date, b.order_deadline, b.pickup_start, b.pickup_end, b.pickup_address,
           b.unit_price, b.member_price, {MY_PRICE} AS my_price, b.total_qty,
           b.total_qty - st.reserved - st.completed AS available
    FROM supply_batch b
    JOIN meal_item m ON m.item_id = b.item_id
    JOIN category c  ON c.category_id = m.category_id
    JOIN store s     ON s.store_id = m.store_id
    CROSS JOIN (SELECT EXISTS (SELECT 1 FROM ntu_member n
                               WHERE n.user_id = %(uid)s AND n.verified_at <= now()) AS member) me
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
    model_config = ConfigDict(str_strip_whitespace=True)  # 只有空白也算沒填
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


@router.get("/batches", summary="瀏覽／搜尋目前可訂的剩食（可依店家、分類、價格、取餐時段篩選）")
def search_batches(request: Request, bg: BackgroundTasks, keyword: str | None = None,
                   category_id: int | None = None, store_id: int | None = None,
                   supply_date: date | None = None,
                   min_price: int | None = Query(None, ge=0, description="要付的價格（my_price）至少多少"),
                   max_price: int | None = Query(None, ge=0, description="要付的價格（my_price）最多多少"),
                   pickup_from: time | None = Query(None, description="取餐時段和 pickup_from～pickup_to 有重疊"),
                   pickup_to: time | None = Query(None, description="例如 18:00～19:30 都有空 → 兩個都填"),
                   user: dict = Depends(current_user)):
    keyword = keyword.strip() if keyword and keyword.strip() else None
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(400, "價格下限不能高於上限")
    if pickup_from is not None and pickup_to is not None and pickup_from >= pickup_to:
        raise HTTPException(400, "取餐時段的開始要早於結束")
    with pool.connection() as conn:
        rows = conn.execute(BATCH_SQL + f"""
              AND (%(kw)s::text IS NULL OR m.item_name ILIKE '%%' || %(kw)s || '%%'
                                        OR s.store_name ILIKE '%%' || %(kw)s || '%%')
              AND (%(cat)s::bigint IS NULL OR m.category_id = %(cat)s)
              AND (%(store)s::bigint IS NULL OR s.store_id = %(store)s)
              AND (%(day)s::date IS NULL OR b.supply_date = %(day)s)
              AND (%(minp)s::numeric IS NULL OR {MY_PRICE} >= %(minp)s)
              AND (%(maxp)s::numeric IS NULL OR {MY_PRICE} <= %(maxp)s)
              AND (%(pf)s::time IS NULL OR b.pickup_end > %(pf)s)
              AND (%(pt)s::time IS NULL OR b.pickup_start < %(pt)s)
            ORDER BY b.supply_date, b.order_deadline, b.batch_id
        """, {"uid": user["user_id"], "kw": keyword, "cat": category_id, "store": store_id,
              "day": supply_date, "minp": min_price, "maxp": max_price,
              "pf": pickup_from, "pt": pickup_to}).fetchall()
        category = None
        if keyword and category_id is not None:  # search_log 的篩選條件存分類「名稱」（和生成資料一樣）
            category = conn.execute("SELECT category_name FROM category WHERE category_id = %s",
                                    [category_id]).fetchone()

    # 行為紀錄（MongoDB search_log）：回應送出後才寫，不拖慢搜尋
    now = datetime.now(timezone.utc)
    session_id = track_listing(user["user_id"], now, keyword, store_id, [r["batch_id"] for r in rows])
    if keyword:  # 有輸入關鍵字才算「搜尋」；只篩選分類、店家、日期的瀏覽不記
        filters = {}
        if category:
            filters["category"] = category["category_name"]
        elif category_id is not None:  # 不存在的分類（結果一定是 0 筆）
            filters["category_id"] = category_id
        if store_id is not None:
            filters["store_id"] = store_id
        if supply_date is not None:
            filters["supply_date"] = supply_date.isoformat()
        if min_price is not None:
            filters["min_price"] = min_price
        if max_price is not None:
            filters["max_price"] = max_price  # 和組員一的生成資料同名
        if pickup_from is not None:
            filters["pickup_from"] = pickup_from.strftime("%H:%M")  # MongoDB 不能存 time，存成字串
        if pickup_to is not None:
            filters["pickup_to"] = pickup_to.strftime("%H:%M")
        bg.add_task(log_search, {
            "user_id": user["user_id"], "session_id": session_id, "keyword": keyword,
            "filters": filters, "result_count": len(rows), "searched_at": now,
            "device": device_of(request.headers.get("user-agent"))})
    return rows


@router.get("/batches/{batch_id}", summary="餐點詳細資訊（會記錄瀏覽行為）")
def batch_detail(batch_id: int, request: Request, bg: BackgroundTasks,
                 user: dict = Depends(current_user)):
    with pool.connection() as conn:
        row = conn.execute(BATCH_SQL + " AND b.batch_id = %(bid)s",
                           {"uid": user["user_id"], "bid": batch_id}).fetchone()
    if row is None:
        raise HTTPException(404, "這個餐點不存在、已截止或已下架")

    # 行為紀錄（MongoDB view_log）：品名、店名、分類、價格存「瀏覽當下」的快照，分析時不必回 PostgreSQL join
    now = datetime.now(timezone.utc)
    session_id, source, search_keyword = track_view(user["user_id"], now, batch_id)
    bg.add_task(log_view, {
        "user_id": user["user_id"], "session_id": session_id, "batch_id": batch_id,
        "item_id": row["item_id"], "item_name": row["item_name"],
        "store_id": row["store_id"], "store_name": row["store_name"],
        "category": row["category_name"], "price": row["unit_price"],  # price = 原價（和生成資料一樣）
        "source": source, "search_keyword": search_keyword, "viewed_at": now,
        "device": device_of(request.headers.get("user-agent")), "ordered": False, "order_id": None})
    return row


@router.post("/orders", summary="下單（交易＋防超賣）")
def create_order(body: OrderIn, bg: BackgroundTasks, user: dict = Depends(consumer)):
    result = place_order(user["user_id"], [(i.batch_id, i.quantity) for i in body.items])
    # 訂單已經 COMMIT 才標記 MongoDB 的瀏覽紀錄（ordered = true）；標記失敗不影響訂單
    session_id = track_order(user["user_id"], datetime.now(timezone.utc))
    bg.add_task(mark_ordered, user["user_id"], session_id, result["order_id"],
                sorted({i.batch_id for i in body.items}))
    return result


@router.get("/orders/mine", summary="我的訂單（可依狀態、取餐日期範圍查詢歷史訂單；新到舊，用 limit、offset 分頁）")
def my_orders(status: str | None = None, date_from: date | None = None, date_to: date | None = None,
              pg: dict = Depends(page), user: dict = Depends(consumer)):
    check_date_range(date_from, date_to)
    with pool.connection() as conn:
        return list_orders(conn, "o.user_id = %(uid)s" + DATE_RANGE,
                           {"uid": user["user_id"], "status": status, "df": date_from, "dt": date_to}, **pg)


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


@router.post("/orders/{order_id}/cancel", summary="消費者取消訂單（取餐開始前）")
def cancel_order(order_id: int, body: ReasonIn, user: dict = Depends(consumer)):
    with pool.connection() as conn, conn.transaction():
        # 計畫書 1.3.5(1)：消費者可在「取餐開始前」取消自己的待取餐訂單
        o = order_window(conn, "o.order_id = %(oid)s", {"oid": order_id})
        if o is None or o["user_id"] != user["user_id"]:
            raise HTTPException(404, "找不到這張訂單")
        if o["now"] >= o["pickup_from"]:
            raise HTTPException(400, "已經到取餐時間，不能取消；有問題請聯絡店家")
        change_status(conn, order_id, "消費者取消", user["user_id"], body.reason)
    return {"ok": True, "message": "已取消，預留的份數已釋出"}
