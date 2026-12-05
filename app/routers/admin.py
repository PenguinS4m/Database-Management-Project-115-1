"""平台營運人員：店家、分類、帳號、角色、店家授權、處理異常（批次、訂單）、平台概況。
全部「不刪資料」：停用改 status、撤銷填 revoked_at、取消訂單改狀態並留下狀態歷史"""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..db import pool
from ..order_service import (DATE_RANGE, STOCK, change_status, check_date_range, default_period,
                             ensure_not_overdue, list_orders, order_window, page)
from ..security import require

router = APIRouter(prefix="/admin", tags=["平台營運人員"])
operator = require("平台營運人員")


class StoreIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)  # 只有空白也算沒填
    store_name: str = Field(min_length=1, max_length=50)
    contact: str = Field(min_length=1, max_length=20)
    address: str = Field(min_length=1, max_length=100)
    status: Literal["營運中", "停用"] = "營運中"


class StoreCreateIn(StoreIn):
    manager_user_id: int = Field(description="第一位商家人員（每家店至少要有一位，要先有商家人員角色）")


class BatchStatusIn(BaseModel):
    status: Literal["開放", "停止"]


class ReasonIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=200)


class CategoryIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    category_name: str = Field(min_length=1, max_length=30)


class UserStatusIn(BaseModel):
    status: Literal["啟用", "停用"]


class RoleIn(BaseModel):
    role: Literal["消費者", "商家人員", "平台營運人員"]


class ManagerIn(BaseModel):
    user_id: int


def ensure_store_keeps_manager(conn, store_ids: list[int], leaving_user_id: int):
    """撤銷授權前確認：每家店扣掉這個人之後至少還有一位商家人員（計畫書 1.3.1）。
    停用的店也一樣：店家停用後，授權人員還要處理未結的訂單（計畫書 1.3.6）。
    併行控制：先鎖住店家那一列（FOR UPDATE）再數人數。兩位營運人員同時撤銷同一家店
    最後兩個人時，第二位會等第一位 COMMIT，再重新數 → 發現只剩一人 → 擋下。"""
    if not store_ids:
        return
    conn.execute("SELECT 1 FROM store WHERE store_id = ANY(%s) ORDER BY store_id FOR UPDATE",
                 [store_ids])
    alone = conn.execute("""
        SELECT s.store_name FROM store s
        WHERE s.store_id = ANY(%s)
          AND NOT EXISTS (SELECT 1 FROM active_manage am
                          WHERE am.store_id = s.store_id AND am.user_id <> %s)
    """, [store_ids, leaving_user_id]).fetchall()
    if alone:
        names = "、".join(r["store_name"] for r in alone)
        raise HTTPException(400, f"「{names}」只剩這位商家人員，請先授權其他人再撤銷")


def grant_store(conn, user_id: int, store_id: int):
    """授權商家人員管理店家：manage 第一次才新增，manage_period 每次授權新增一筆。
    不是商家人員 → 組員一的 trigger 擋；帳號或店家不存在 → 外鍵擋。呼叫端要包在交易裡。
    併行控制：先對這個帳號加共享鎖（FOR SHARE）。同一時間有人在撤銷他的商家人員角色（revoke_role 會先
    FOR NO KEY UPDATE 鎖同一列）時，兩邊會排隊：授權先完成 → 撤銷時看得到這家店，只剩他就擋下；
    撤銷先完成 → 授權時 trigger 發現他已經不是商家人員而擋下。不會留下沒人管、或授權給非商家人員的店"""
    conn.execute("SELECT 1 FROM users WHERE user_id = %s FOR SHARE", [user_id])
    conn.execute("INSERT INTO manage (user_id, store_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                 [user_id, store_id])
    conn.execute("INSERT INTO manage_period (user_id, store_id) VALUES (%s, %s)", [user_id, store_id])


# ---------------- 店家 ----------------
@router.get("/stores", summary="所有店家（含停用、目前商家人員數）")
def list_stores(user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT s.*, (SELECT count(*) FROM active_manage am WHERE am.store_id = s.store_id) AS manager_count
            FROM store s ORDER BY s.store_id
        """).fetchall()


@router.post("/stores", summary="新增合作店家（同時授權第一位商家人員：每家店至少要有一位）")
def create_store(body: StoreCreateIn, user: dict = Depends(operator)):
    # 交易：店家和第一筆授權一起成功、一起失敗 → 不會出現沒有人管的店家
    with pool.connection() as conn, conn.transaction():
        store = conn.execute(
            "INSERT INTO store (store_name, contact, address, status) VALUES (%s, %s, %s, %s) "
            "RETURNING store_id", [body.store_name, body.contact, body.address, body.status]).fetchone()
        grant_store(conn, body.manager_user_id, store["store_id"])
    return store


@router.put("/stores/{store_id}", summary="修改店家資料／停用店家")
def update_store(store_id: int, body: StoreIn, user: dict = Depends(operator)):
    with pool.connection() as conn:
        n = conn.execute(
            "UPDATE store SET store_name = %s, contact = %s, address = %s, status = %s WHERE store_id = %s",
            [body.store_name, body.contact, body.address, body.status, store_id]).rowcount
    if n == 0:
        raise HTTPException(404, "找不到這家店")
    return {"ok": True}


# ---------------- 分類 ----------------
@router.post("/categories", summary="新增餐點分類")
def create_category(body: CategoryIn, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("INSERT INTO category (category_name) VALUES (%s) RETURNING category_id",
                            [body.category_name]).fetchone()


@router.put("/categories/{category_id}", summary="修改分類名稱")
def update_category(category_id: int, body: CategoryIn, user: dict = Depends(operator)):
    with pool.connection() as conn:
        n = conn.execute("UPDATE category SET category_name = %s WHERE category_id = %s",
                         [body.category_name, category_id]).rowcount
    if n == 0:
        raise HTTPException(404, "找不到這個分類")
    return {"ok": True}


# ---------------- 帳號與角色 ----------------
@router.get("/users", summary="搜尋帳號（姓名或 Email，最多 100 筆）")
def list_users(keyword: str | None = None, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT u.user_id, u.user_name, u.email, u.status,
                   ARRAY(SELECT r.role FROM active_user_role r
                         WHERE r.user_id = u.user_id ORDER BY r.role) AS roles,
                   (n.user_id IS NOT NULL) AS ntu_verified
            FROM users u LEFT JOIN ntu_member n ON n.user_id = u.user_id
            WHERE %(kw)s::text IS NULL OR u.user_name ILIKE '%%' || %(kw)s || '%%'
                                       OR u.email ILIKE '%%' || %(kw)s || '%%'
            ORDER BY u.user_id LIMIT 100
        """, {"kw": keyword or None}).fetchall()


@router.put("/users/{user_id}/status", summary="停用／啟用帳號（停用後不能登入）")
def set_user_status(user_id: int, body: UserStatusIn, user: dict = Depends(operator)):
    if user_id == user["user_id"]:
        raise HTTPException(400, "不能停用自己的帳號")
    with pool.connection() as conn:
        n = conn.execute("UPDATE users SET status = %s WHERE user_id = %s",
                         [body.status, user_id]).rowcount
    if n == 0:
        raise HTTPException(404, "找不到這個帳號")
    return {"ok": True}


@router.get("/users/{user_id}/roles", summary="帳號的角色歷史（含已撤銷）")
def role_history(user_id: int, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("SELECT role, granted_at, revoked_at FROM user_role WHERE user_id = %s "
                            "ORDER BY granted_at", [user_id]).fetchall()


@router.post("/users/{user_id}/roles", summary="授予角色（商家人員與營運人員互斥，由 trigger 檢查）")
def grant_role(user_id: int, body: RoleIn, user: dict = Depends(operator)):
    with pool.connection() as conn:
        conn.execute("INSERT INTO user_role (user_id, role) VALUES (%s, %s)", [user_id, body.role])
    return {"ok": True}


@router.post("/users/{user_id}/roles/revoke", summary="撤銷角色（填撤銷時間，保留歷史）")
def revoke_role(user_id: int, body: RoleIn, user: dict = Depends(operator)):
    if user_id == user["user_id"] and body.role == "平台營運人員":
        raise HTTPException(400, "不能撤銷自己的營運人員身分")
    with pool.connection() as conn, conn.transaction():
        if body.role == "商家人員":
            # 撤銷商家人員 → 組員一的 trigger 會自動撤銷他所有店家授權，所以先確認每家店還有別人。
            # 先鎖住這個帳號（和 grant_store 的 FOR SHARE 互斥），才不會漏掉同時間正在授權給他的店
            conn.execute("SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE", [user_id])
            stores = [r["store_id"] for r in conn.execute(
                "SELECT store_id FROM active_manage WHERE user_id = %s", [user_id])]
            ensure_store_keeps_manager(conn, stores, user_id)
        n = conn.execute("UPDATE user_role SET revoked_at = now() "
                         "WHERE user_id = %s AND role = %s AND revoked_at IS NULL",
                         [user_id, body.role]).rowcount
        if n == 0:
            raise HTTPException(404, "這個帳號目前沒有這個角色")
    return {"ok": True}


# ---------------- 店家授權（商家人員 ↔ 店家）----------------
@router.get("/stores/{store_id}/managers", summary="店家的授權紀錄（目前有效的排前面）")
def list_managers(store_id: int, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT mp.user_id, u.user_name, u.email, mp.granted_at, mp.revoked_at,
                   (mp.revoked_at IS NULL) AS active
            FROM manage_period mp JOIN users u ON u.user_id = mp.user_id
            WHERE mp.store_id = %s
            ORDER BY (mp.revoked_at IS NULL) DESC, mp.granted_at DESC
        """, [store_id]).fetchall()


@router.post("/stores/{store_id}/managers", summary="授權商家人員管理店家")
def grant_manager(store_id: int, body: ManagerIn, user: dict = Depends(operator)):
    # 交易：manage（第一次才新增）＋ manage_period（每次授權新增一筆）
    with pool.connection() as conn, conn.transaction():
        grant_store(conn, body.user_id, store_id)
    return {"ok": True}


@router.post("/stores/{store_id}/managers/{user_id}/revoke", summary="撤銷店家授權（保留歷史）")
def revoke_manager(store_id: int, user_id: int, user: dict = Depends(operator)):
    with pool.connection() as conn, conn.transaction():
        ensure_store_keeps_manager(conn, [store_id], user_id)
        n = conn.execute("UPDATE manage_period SET revoked_at = now() "
                         "WHERE user_id = %s AND store_id = %s AND revoked_at IS NULL",
                         [user_id, store_id]).rowcount
        if n == 0:
            raise HTTPException(404, "這個人目前沒有管理這家店")
    return {"ok": True}


# ---------------- 處理異常：批次 ----------------
@router.get("/batches", summary="查詢批次（預設今天；可依店家、狀態篩選），含預留、已取、剩餘份數")
def list_batches(store_id: int | None = None, supply_date: date | None = None,
                 status: Literal["開放", "停止"] | None = None, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute(f"""
            SELECT b.*, m.item_name, m.store_id, s.store_name, st.reserved, st.completed,
                   b.total_qty - st.reserved - st.completed AS available
            FROM supply_batch b
            JOIN meal_item m ON m.item_id = b.item_id
            JOIN store s     ON s.store_id = m.store_id
            {STOCK}
            WHERE b.supply_date = COALESCE(%(day)s::date, CURRENT_DATE)
              AND (%(sid)s::bigint IS NULL OR m.store_id = %(sid)s)
              AND (%(st)s::text IS NULL OR b.status = %(st)s)
            ORDER BY s.store_id, b.pickup_start, b.batch_id
        """, {"day": supply_date, "sid": store_id, "st": status}).fetchall()


@router.put("/batches/{batch_id}/status", summary="停止（或重新開放）異常批次的新預訂；已成立的訂單不受影響")
def set_batch_status(batch_id: int, body: BatchStatusIn, user: dict = Depends(operator)):
    # 單一 UPDATE：有人正在下單時，下單交易已經用 FOR UPDATE 鎖住這個批次 → 這裡會等它結束再改
    with pool.connection() as conn:
        n = conn.execute("UPDATE supply_batch SET status = %s WHERE batch_id = %s",
                         [body.status, batch_id]).rowcount
    if n == 0:
        raise HTTPException(404, "找不到這個批次")
    return {"ok": True}


# ---------------- 處理異常：訂單 ----------------
@router.get("/orders", summary="查詢訂單歷史（可依店家、消費者、狀態、取餐日期；沒指定消費者也沒指定日期時"
                               "只列今天的；新到舊，用 limit、offset 分頁）")
def search_orders(store_id: int | None = None, user_id: int | None = None, status: str | None = None,
                  date_from: date | None = None, date_to: date | None = None,
                  pg: dict = Depends(page), user: dict = Depends(operator)):
    check_date_range(date_from, date_to)
    # 什麼都沒指定就要彙整全平台的訂單，太慢也看不完 → 預設只看今天取餐的
    today_only = user_id is None and date_from is None and date_to is None
    with pool.connection() as conn:
        rows = list_orders(conn, """(%(sid)s::bigint IS NULL OR o.store_id = %(sid)s)
                                    AND (%(uid)s::bigint IS NULL OR o.user_id = %(uid)s)
                                    AND (NOT %(today)s OR b.supply_date = CURRENT_DATE)""" + DATE_RANGE,
                           {"sid": store_id, "uid": user_id, "today": today_only, "status": status,
                            "df": date_from, "dt": date_to}, **pg)
    for r in rows:
        r.pop("pickup_code")  # 取餐碼只給消費者本人看
    return rows


@router.post("/orders/{order_id}/cancel",
             summary="代商家取消訂單（取餐結束前；狀態記為「商家取消」，操作者記為這位營運人員）")
def cancel_for_store(order_id: int, body: ReasonIn, user: dict = Depends(operator)):
    # 計畫書 1.3.6：平台代商家取消時歸為「商家取消」，另記錄實際操作者（status_log.operator_id）
    with pool.connection() as conn, conn.transaction():
        o = order_window(conn, "o.order_id = %(oid)s", {"oid": order_id})
        if o is None:
            raise HTTPException(404, "找不到這張訂單")
        ensure_not_overdue(o)  # 取餐結束後沒來拿 → 由系統記為逾時未取
        change_status(conn, order_id, "商家取消", user["user_id"], body.reason)
    return {"ok": True}


# ---------------- 平台概況 ----------------
# 計畫書 1.4 平台營運人員(3)：依日期與店家彙整供應量、完成取餐量及取消、逾時的訂單數。
# 供應量從批次算（supply），訂單先彙總成「每張訂單一列」（ord：同一張訂單的明細都是同一天、同一家店），
# 再依日期與店家加總，兩邊用 LEFT JOIN 合併 → 有供應但沒人訂的店家也會列出來
OVERVIEW_SQL = """
    WITH b AS (
        SELECT b.batch_id, b.supply_date, m.store_id, b.total_qty
        FROM supply_batch b JOIN meal_item m ON m.item_id = b.item_id
        WHERE b.supply_date BETWEEN %(df)s AND %(dt)s
          AND (%(sid)s::bigint IS NULL OR m.store_id = %(sid)s)
    ), supply AS (
        SELECT supply_date, store_id, count(*) AS batches, SUM(total_qty) AS supplied_qty
        FROM b GROUP BY supply_date, store_id
    ), ord AS (
        SELECT o.order_id, o.status, o.store_id, MIN(b.supply_date) AS supply_date, SUM(c.quantity) AS qty
        FROM orders o
        JOIN contain c ON c.order_id = o.order_id
        JOIN b         ON b.batch_id = c.batch_id
        GROUP BY o.order_id
    ), agg AS (
        SELECT supply_date, store_id,
               count(*)                                                       AS orders,
               count(*) FILTER (WHERE status = '已完成')                      AS completed_orders,
               SUM(qty) FILTER (WHERE status = '已完成')                      AS completed_qty,
               count(*) FILTER (WHERE status IN ('消費者取消', '商家取消'))   AS cancelled_orders,
               count(*) FILTER (WHERE status = '逾時未取')                    AS expired_orders,
               count(*) FILTER (WHERE status = '待取餐')                      AS pending_orders
        FROM ord GROUP BY supply_date, store_id
    )
    SELECT sp.supply_date, sp.store_id, s.store_name,
           sp.batches::int, sp.supplied_qty::int,
           COALESCE(a.completed_qty, 0)::int    AS completed_qty,
           COALESCE(a.orders, 0)::int           AS orders,
           COALESCE(a.completed_orders, 0)::int AS completed_orders,
           COALESCE(a.cancelled_orders, 0)::int AS cancelled_orders,
           COALESCE(a.expired_orders, 0)::int   AS expired_orders,
           COALESCE(a.pending_orders, 0)::int   AS pending_orders
    FROM supply sp
    JOIN store s     ON s.store_id = sp.store_id
    LEFT JOIN agg a  ON a.supply_date = sp.supply_date AND a.store_id = sp.store_id
    ORDER BY sp.supply_date DESC, sp.store_id
"""
OVERVIEW_FIELDS = ("batches", "supplied_qty", "completed_qty", "orders", "completed_orders",
                   "cancelled_orders", "expired_orders", "pending_orders")


@router.get("/overview", summary="平台概況：依日期與店家彙整供應量、完成取餐量、取消與逾時訂單數（預設近 7 天）")
def overview(date_from: date | None = None, date_to: date | None = None, store_id: int | None = None,
             user: dict = Depends(operator)):
    with pool.connection() as conn:
        date_from, date_to = default_period(conn, date_from, date_to)
        rows = conn.execute(OVERVIEW_SQL, {"df": date_from, "dt": date_to, "sid": store_id}).fetchall()
    return {"date_from": date_from, "date_to": date_to, "rows": rows,
            "total": {k: sum(r[k] for r in rows) for k in OVERVIEW_FIELDS}}
