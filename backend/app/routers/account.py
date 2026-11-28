"""帳號：註冊、登入、我的資料、改密碼、臺大身分驗證（所有角色共用）"""
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import config
from ..db import pool
from ..security import current_user, make_token

router = APIRouter(tags=["帳號"])


class RegisterIn(BaseModel):
    user_name: str = Field(min_length=1, max_length=30)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=50)
    password: str = Field(min_length=8, max_length=72)


class LoginIn(BaseModel):
    email: str
    password: str


class PasswordIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=72)


class NtuCodeIn(BaseModel):
    ntu_email: str = Field(pattern=r"(?i)^[^@\s]+@(g\.)?ntu\.edu\.tw$", max_length=50)
    identity: Literal["學生", "教職員"]


class NtuVerifyIn(BaseModel):
    code: str


def profile(user_id: int) -> dict:
    """登入後前端需要的資訊：角色（決定顯示哪些選單）、臺大身分、管理的店家"""
    with pool.connection() as conn:
        return conn.execute("""
            SELECT u.user_id, u.user_name, u.email,
                   ARRAY(SELECT r.role FROM active_user_role r
                         WHERE r.user_id = u.user_id ORDER BY r.role) AS roles,
                   n.identity AS ntu_identity, n.ntu_email,
                   COALESCE((SELECT json_agg(json_build_object('store_id', s.store_id,
                                                               'store_name', s.store_name)
                                             ORDER BY s.store_id)
                             FROM active_manage am JOIN store s ON s.store_id = am.store_id
                             WHERE am.user_id = u.user_id), '[]') AS managed_stores
            FROM users u
            LEFT JOIN ntu_member n ON n.user_id = u.user_id
            WHERE u.user_id = %s
        """, [user_id]).fetchone()


@router.post("/auth/register", summary="註冊（自動取得消費者身分）")
def register(body: RegisterIn):
    # 交易：建帳號 ＋ 給「消費者」角色，兩件事要嘛都成功、要嘛都不做
    with pool.connection() as conn, conn.transaction():
        user_id = conn.execute(
            "INSERT INTO users (user_name, password, email) "
            "VALUES (%s, crypt(%s, gen_salt('bf')), %s) RETURNING user_id",
            [body.user_name, body.password, body.email.lower()]).fetchone()["user_id"]
        conn.execute("INSERT INTO user_role (user_id, role) VALUES (%s, '消費者')", [user_id])
    return {"token": make_token(user_id), **profile(user_id)}


@router.post("/auth/login", summary="登入，取得 token")
def login(body: LoginIn):
    with pool.connection() as conn:
        # 密碼比對交給 pgcrypto：crypt(輸入的密碼, 資料庫裡的雜湊) 會等於雜湊本身
        user = conn.execute(
            "SELECT user_id, status FROM users WHERE email = %s AND password = crypt(%s, password)",
            [body.email.lower(), body.password]).fetchone()
    if user is None:
        raise HTTPException(401, "Email 或密碼錯誤")
    if user["status"] != "啟用":
        raise HTTPException(403, "帳號已停用，請聯絡平台營運人員")
    return {"token": make_token(user["user_id"]), **profile(user["user_id"])}


@router.get("/me", summary="我的資料（角色、臺大身分、管理的店家）")
def me(user: dict = Depends(current_user)):
    return profile(user["user_id"])


@router.put("/me/password", summary="修改密碼")
def change_password(body: PasswordIn, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        n = conn.execute(
            "UPDATE users SET password = crypt(%s, gen_salt('bf')) "
            "WHERE user_id = %s AND password = crypt(%s, password)",
            [body.new_password, user["user_id"], body.old_password]).rowcount
    if n == 0:
        raise HTTPException(400, "舊密碼錯誤")
    return {"ok": True}


# 臺大身分驗證：① 寄驗證碼 → ② 輸入驗證碼。驗證碼暫存在記憶體（後端重開就清空，10 分鐘有效）
_pending: dict[int, dict] = {}


@router.post("/me/ntu/send-code", summary="臺大身分驗證①：寄驗證碼到臺大信箱")
def ntu_send_code(body: NtuCodeIn, user: dict = Depends(current_user)):
    code = f"{secrets.randbelow(10**6):06d}"
    _pending[user["user_id"]] = {"ntu_email": body.ntu_email.lower(), "identity": body.identity,
                                 "code": code, "expires": time.time() + 600}
    print(f"[模擬寄信] 寄給 {body.ntu_email} 的驗證碼：{code}")  # 正式系統在這裡改成真的寄信
    result = {"message": "驗證碼已寄出，10 分鐘內有效"}
    if config.DEV_MODE:
        result["dev_code"] = code  # 開發模式直接回傳，前端測試不用去看後端 console
    return result


@router.post("/me/ntu/verify", summary="臺大身分驗證②：輸入驗證碼")
def ntu_verify(body: NtuVerifyIn, user: dict = Depends(current_user)):
    p = _pending.get(user["user_id"])
    if p is None or p["expires"] < time.time() or body.code.strip() != p["code"]:
        raise HTTPException(400, "驗證碼錯誤或已過期")
    with pool.connection() as conn:
        conn.execute("INSERT INTO ntu_member (user_id, identity, ntu_email) VALUES (%s, %s, %s)",
                     [user["user_id"], p["identity"], p["ntu_email"]])
    _pending.pop(user["user_id"], None)
    return {"ok": True, "message": "驗證成功，之後下單自動套用臺大優惠價"}
