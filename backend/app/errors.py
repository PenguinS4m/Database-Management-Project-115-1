"""把錯誤統一轉成 {"detail": "中文訊息"}，前端直接顯示 detail 就好"""
import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

# 資料庫 constraint 名稱 → 中文訊息（名稱是 PostgreSQL 依組員一的 schema 自動取的）
MESSAGES = {
    "users_email_key": "這個 Email 已經註冊過了",
    "ntu_member_pkey": "你已經完成臺大身分驗證了",
    "ntu_member_ntu_email_key": "這個臺大信箱已經被其他帳號驗證過",
    "ntu_member_ntu_email_check": "請使用臺大信箱（@ntu.edu.tw 或 @g.ntu.edu.tw）",
    "uq_user_role_active": "這個帳號已經有這個角色了",
    "uq_manage_period_active": "這個人已經在管理這家店了",
    "manage_user_id_fkey": "找不到這個帳號",
    "manage_store_id_fkey": "找不到這家店",
    "user_role_user_id_fkey": "找不到這個帳號",
    "meal_item_category_id_fkey": "找不到這個分類",
    "category_category_name_key": "分類名稱重複了",
    "supply_batch_check": "時間順序不對：預訂截止 ≤ 取餐開始 < 取餐結束",
    "supply_batch_check1": "臺大優惠價不能高於原價",
}


def register_error_handlers(app: FastAPI):
    @app.exception_handler(psycopg.Error)
    async def db_error(request: Request, e: psycopg.Error):
        diag = e.diag
        if e.sqlstate == "P0001":  # 組員一 trigger 的 RAISE EXCEPTION，訊息本來就是中文
            return JSONResponse(status_code=400, content={"detail": diag.message_primary})
        if diag.constraint_name in MESSAGES:
            status = 409 if e.sqlstate == "23505" else 400  # 23505 = 資料重複
            return JSONResponse(status_code=status, content={"detail": MESSAGES[diag.constraint_name]})
        if e.sqlstate and e.sqlstate.startswith("23"):  # 其他違反資料庫規則（check、外鍵…）
            return JSONResponse(status_code=400,
                                content={"detail": f"資料不符合規則（{diag.constraint_name}）"})
        print("[資料庫錯誤]", repr(e))
        return JSONResponse(status_code=500, content={"detail": "伺服器發生錯誤，請稍後再試"})

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, e: RequestValidationError):
        first = e.errors()[0]
        field = ".".join(str(x) for x in first["loc"] if x != "body")
        return JSONResponse(status_code=422, content={"detail": f"欄位格式不正確：{field}（{first['msg']}）"})
