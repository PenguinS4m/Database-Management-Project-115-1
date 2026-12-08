"""測試共用設定
- 用獨立的測試資料庫（例如 ntu_food_test），每次跑測試都重建，不會動到正式資料
- MongoDB 用 mongomock 模擬，沒裝 MongoDB 也能跑
執行：在 backend 資料夾  python -m pytest -v"""
import os
import pathlib
from datetime import date, timedelta

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

ROOT = pathlib.Path(__file__).resolve().parents[2]  # 專案最上層（backend/ 的上一層）
DB_DIR = ROOT / "database"  # 組員一的 schema.sql、seed_small.sql 放這裡

# 測試資料庫 = 正式資料庫名稱 + "_test"（也可以在 .env 設 TEST_DATABASE_URL）
load_dotenv(ROOT / ".env")
_info = conninfo_to_dict(os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/ntu_food"))
_info["dbname"] = _info.get("dbname", "ntu_food") + "_test"
TEST_URL = os.getenv("TEST_DATABASE_URL") or make_conninfo(**_info)
os.environ["DATABASE_URL"] = TEST_URL     # 一定要在 import app 之前設定
os.environ["EXPIRE_CHECK_SECONDS"] = "3600"  # 測試時由測試自己呼叫逾時處理

import mongomock  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402

FUTURE = (date.today() + timedelta(days=2)).isoformat()  # 測試批次都放在後天，任何時間跑都還沒截止
TAIPEI = "-c timezone=Asia/Taipei"  # 和後端連線池一樣用臺灣時間：CURRENT_DATE、now() 才會和 API 一致


def reset_db():
    info = conninfo_to_dict(TEST_URL)
    try:
        psycopg.connect(TEST_URL).close()
    except psycopg.OperationalError:  # 測試資料庫還不存在 → 建一個
        name, info["dbname"] = info["dbname"], "postgres"
        with psycopg.connect(make_conninfo(**info), autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(TEST_URL, autocommit=True, options=TAIPEI) as conn:
        for name in ("schema.sql", "seed_small.sql"):
            conn.execute((DB_DIR / name).read_text(encoding="utf-8"))


def query(q: str, params=()):
    """直接對測試資料庫下 SQL（有結果就回傳 list[dict]）"""
    with psycopg.connect(TEST_URL, autocommit=True, row_factory=dict_row, options=TAIPEI) as conn:
        cur = conn.execute(q, params)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="session")
def client():
    reset_db()
    fake = mongomock.MongoClient().db  # 假的 MongoDB
    db.search_log, db.view_log = fake.search_log, fake.view_log
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def h(client):
    """各測試帳號登入後的 header，例如 h["ming"]"""
    out = {}
    for name in ("ops", "owner", "staff", "ming", "hua", "yu"):
        r = client.post("/auth/login", json={"email": f"{name}@test.com", "password": "test1234"})
        assert r.status_code == 200, r.text
        out[name] = {"Authorization": f"Bearer {r.json()['token']}"}
    return out


@pytest.fixture()
def new_batch(client, h):
    """建立一個後天的新批次（每個測試用自己的批次，互不影響）"""
    def make(store_id=1, item_id=1, qty=5, price=60, member_price=None, pickup_start="20:00",
             who="owner"):
        r = client.post(f"/merchant/stores/{store_id}/batches", headers=h[who], json={
            "item_id": item_id, "supply_date": FUTURE, "total_qty": qty, "unit_price": price,
            "member_price": member_price, "order_deadline": "19:30",
            "pickup_start": pickup_start, "pickup_end": "21:00"})
        assert r.status_code == 200, r.text
        return r.json()["batch_id"]
    return make
