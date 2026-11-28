"""商家人員：管理「自己被授權的店家」的品項、供應批次、訂單與取餐核銷"""
from datetime import date, time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import pool
from ..order_service import STOCK, change_status, list_orders
from ..security import check_manages, require

router = APIRouter(prefix="/merchant", tags=["商家人員"])
merchant = require("商家人員")


class ItemIn(BaseModel):
    category_id: int
    item_name: str = Field(min_length=1, max_length=50)
    description: str = Field(max_length=200)
    reminder: str = Field(max_length=100)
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
    """只開放改數量、價格、開放／停止。時間要改 → 停止這批再刊登新的一批（避免舊訂單時段對不上）"""
    total_qty: int = Field(ge=0)
    unit_price: int = Field(ge=0)
    member_price: int | None = Field(default=None, ge=0)
    status: Literal["開放", "停止"]


class PickupIn(BaseModel):
    pickup_code: str = Field(min_length=1, max_length=10)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


@router.get("/stores", summary="我目前管理的店家")
def my_stores(user: dict = Depends(merchant)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT s.store_id, s.store_name, s.contact, s.address, s.status
            FROM active_manage am JOIN store s ON s.store_id = am.store_id
            WHERE am.user_id = %s ORDER BY s.store_id
        """, [user["user_id"]]).fetchall()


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


@router.put("/items/{item_id}", summary="修改品項／上架、下架（不刪除）")
def update_item(item_id: int, body: ItemIn, user: dict = Depends(merchant)):
    with pool.connection() as conn:
        item = conn.execute("SELECT store_id FROM meal_item WHERE item_id = %s", [item_id]).fetchone()
        if item is None:
            raise HTTPException(404, "找不到這個品項")
        check_manages(conn, user["user_id"], item["store_id"])
        conn.execute("""
            UPDATE meal_item SET category_id = %s, item_name = %s, description = %s,
                                 reminder = %s, photo = %s, status = %s
            WHERE item_id = %s
        """, [body.category_id, body.item_name, body.description, body.reminder, body.photo,
              body.status, item_id])
    return {"ok": True}


# ---------------- 供應批次 ----------------
@router.get("/stores/{store_id}/batches", summary="店家的供應批次（含預留、已取、剩餘份數）")
def list_batches(store_id: int, supply_date: date | None = None, user: dict = Depends(merchant)):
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
            ORDER BY b.supply_date, b.pickup_start, b.batch_id
        """, {"sid": store_id, "day": supply_date}).fetchall()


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
        # 和下單一樣先鎖住這個批次：改數量的同時有人下單，也不會算錯
        b = conn.execute("""
            SELECT m.store_id FROM supply_batch b JOIN meal_item m ON m.item_id = b.item_id
            WHERE b.batch_id = %s FOR UPDATE OF b
        """, [batch_id]).fetchone()
        if b is None:
            raise HTTPException(404, "找不到這個批次")
        check_manages(conn, user["user_id"], b["store_id"])
        used = conn.execute(f"SELECT st.reserved + st.completed AS used FROM supply_batch b {STOCK} "
                            f"WHERE b.batch_id = %s", [batch_id]).fetchone()["used"]
        if body.total_qty < used:
            raise HTTPException(400, f"已經有 {used} 份被預訂或取走，供應量不能少於 {used}")
        conn.execute("UPDATE supply_batch SET total_qty = %s, unit_price = %s, member_price = %s, "
                     "status = %s WHERE batch_id = %s",
                     [body.total_qty, body.unit_price, body.member_price, body.status, batch_id])
    return {"ok": True}


# ---------------- 訂單 ----------------
@router.get("/stores/{store_id}/orders", summary="店家訂單（預設今天取餐的，可用 status 篩選）")
def store_orders(store_id: int, supply_date: date | None = None, status: str | None = None,
                 user: dict = Depends(merchant)):
    with pool.connection() as conn:
        check_manages(conn, user["user_id"], store_id)
        rows = list_orders(conn, "o.store_id = %(sid)s AND b.supply_date = COALESCE(%(day)s::date, CURRENT_DATE)",
                           {"sid": store_id, "day": supply_date, "status": status})
    for r in rows:
        r.pop("pickup_code")  # 商家看不到取餐碼，要由消費者出示
    return rows


@router.post("/stores/{store_id}/pickup", summary="憑取餐碼完成取餐")
def pickup(store_id: int, body: PickupIn, user: dict = Depends(merchant)):
    with pool.connection() as conn, conn.transaction():
        check_manages(conn, user["user_id"], store_id)
        o = conn.execute("SELECT order_id, user_id FROM orders WHERE pickup_code = %s AND store_id = %s",
                         [body.pickup_code.strip().upper(), store_id]).fetchone()
        if o is None:
            raise HTTPException(404, "取餐碼錯誤，或不是這家店的訂單")
        change_status(conn, o["order_id"], "已完成", user["user_id"])
    return {"ok": True, "order_id": o["order_id"], "message": "取餐完成"}


@router.post("/orders/{order_id}/cancel", summary="商家取消訂單（需填原因）")
def merchant_cancel(order_id: int, body: ReasonIn, user: dict = Depends(merchant)):
    with pool.connection() as conn, conn.transaction():
        o = conn.execute("SELECT store_id FROM orders WHERE order_id = %s", [order_id]).fetchone()
        if o is None:
            raise HTTPException(404, "找不到這張訂單")
        check_manages(conn, user["user_id"], o["store_id"])
        change_status(conn, order_id, "商家取消", user["user_id"], body.reason)
    return {"ok": True}
