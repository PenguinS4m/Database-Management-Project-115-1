"""登入與權限：token 怎麼發、每個請求怎麼知道「你是誰、你現在有哪些角色」"""
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import config
from .db import pool

bearer = HTTPBearer(auto_error=False)  # 前端在 header 帶：Authorization: Bearer <token>


def make_token(user_id: int) -> str:
    payload = {"sub": str(user_id),
               "exp": datetime.now(timezone.utc) + timedelta(hours=config.TOKEN_HOURS)}
    return jwt.encode(payload, config.JWT_SECRET, algorithm="HS256")


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    """所有需要登入的 API 都會先跑這裡：驗 token → 查帳號狀態 → 查「目前有效」的角色。
    每次都重新查資料庫，所以「停用帳號」「撤銷角色」會立刻生效，不用等 token 過期。"""
    if cred is None:
        raise HTTPException(401, "請先登入")
    try:
        user_id = int(jwt.decode(cred.credentials, config.JWT_SECRET, algorithms=["HS256"])["sub"])
    except jwt.PyJWTError:
        raise HTTPException(401, "登入已失效，請重新登入") from None

    with pool.connection() as conn:
        user = conn.execute("""
            SELECT u.user_id, u.user_name, u.email, u.status,
                   ARRAY(SELECT r.role FROM active_user_role r
                         WHERE r.user_id = u.user_id ORDER BY r.role) AS roles
            FROM users u
            WHERE u.user_id = %s
        """, [user_id]).fetchone()
    if user is None or user["status"] != "啟用":
        raise HTTPException(403, "帳號已停用")
    return user


def require(role: str):
    """產生「必須具有某個角色」的檢查。用法：user: dict = Depends(require("商家人員"))"""
    def checker(user: dict = Depends(current_user)) -> dict:
        if role not in user["roles"]:
            raise HTTPException(403, f"需要「{role}」身分才能使用這個功能")
        return user
    return checker


def check_manages(conn, user_id: int, store_id: int):
    """商家人員只能操作自己「目前」被授權的店家（查組員一的 active_manage view）"""
    ok = conn.execute("SELECT 1 FROM active_manage WHERE user_id = %s AND store_id = %s",
                      [user_id, store_id]).fetchone()
    if ok is None:
        raise HTTPException(403, "你目前沒有這家店的管理權限")
