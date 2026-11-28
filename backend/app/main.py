"""後端入口。啟動：在 backend 資料夾執行  uvicorn app.main:app --reload
API 文件（給組員三）：http://localhost:8000/docs"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import pool
from .errors import register_error_handlers
from .order_service import start_expire_job
from .routers import account, admin, consumer, merchant


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open(wait=True)  # 啟動時連上 PostgreSQL（連不上會直接報錯，比較好抓問題）
    start_expire_job()    # 開始定時處理「逾時未取」
    yield
    pool.close()


app = FastAPI(title="臺大校園剩食交易平台 API", version="1.0", lifespan=lifespan)

# 允許前端從不同網址（例如 http://localhost:5173）呼叫後端
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
register_error_handlers(app)

for r in (account.router, consumer.router, merchant.router, admin.router):
    app.include_router(r)


@app.get("/health", tags=["系統"], summary="檢查後端與資料庫是否正常")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}
