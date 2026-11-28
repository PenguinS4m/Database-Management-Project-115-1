"""平台營運人員：店家、分類、帳號、角色、店家授權。全部「不刪資料」：停用改 status、撤銷填 revoked_at"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import pool
from ..security import require

router = APIRouter(prefix="/admin", tags=["平台營運人員"])
operator = require("平台營運人員")


class StoreIn(BaseModel):
    store_name: str = Field(min_length=1, max_length=50)
    contact: str = Field(min_length=1, max_length=20)
    address: str = Field(min_length=1, max_length=100)
    status: Literal["營運中", "停用"] = "營運中"


class CategoryIn(BaseModel):
    category_name: str = Field(min_length=1, max_length=30)


class UserStatusIn(BaseModel):
    status: Literal["啟用", "停用"]


class RoleIn(BaseModel):
    role: Literal["消費者", "商家人員", "平台營運人員"]


class ManagerIn(BaseModel):
    user_id: int


def ensure_store_keeps_manager(conn, store_ids: list[int], leaving_user_id: int):
    """撤銷授權前確認：每家營運中的店，扣掉這個人之後至少還有一位商家人員。
    併行控制：先鎖住店家那一列（FOR UPDATE）再數人數。兩位營運人員同時撤銷同一家店
    最後兩個人時，第二位會等第一位 COMMIT，再重新數 → 發現只剩一人 → 擋下。"""
    if not store_ids:
        return
    conn.execute("SELECT 1 FROM store WHERE store_id = ANY(%s) ORDER BY store_id FOR UPDATE",
                 [store_ids])
    alone = conn.execute("""
        SELECT s.store_name FROM store s
        WHERE s.store_id = ANY(%s) AND s.status = '營運中'
          AND NOT EXISTS (SELECT 1 FROM active_manage am
                          WHERE am.store_id = s.store_id AND am.user_id <> %s)
    """, [store_ids, leaving_user_id]).fetchall()
    if alone:
        names = "、".join(r["store_name"] for r in alone)
        raise HTTPException(400, f"「{names}」只剩這位商家人員，請先授權其他人再撤銷")


# ---------------- 店家 ----------------
@router.get("/stores", summary="所有店家（含停用、目前商家人員數）")
def list_stores(user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute("""
            SELECT s.*, (SELECT count(*) FROM active_manage am WHERE am.store_id = s.store_id) AS manager_count
            FROM store s ORDER BY s.store_id
        """).fetchall()


@router.post("/stores", summary="新增合作店家")
def create_store(body: StoreIn, user: dict = Depends(operator)):
    with pool.connection() as conn:
        return conn.execute(
            "INSERT INTO store (store_name, contact, address, status) VALUES (%s, %s, %s, %s) "
            "RETURNING store_id", [body.store_name, body.contact, body.address, body.status]).fetchone()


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
            # 撤銷商家人員 → 組員一的 trigger 會自動撤銷他所有店家授權，所以先確認每家店還有別人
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
        conn.execute("INSERT INTO manage (user_id, store_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     [body.user_id, store_id])
        conn.execute("INSERT INTO manage_period (user_id, store_id) VALUES (%s, %s)",
                     [body.user_id, store_id])  # 不是商家人員 → trigger 擋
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
