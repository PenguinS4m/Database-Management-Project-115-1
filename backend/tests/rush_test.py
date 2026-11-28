"""搶購測試（展示／報告用）：模擬很多個前端「同時」搶同一批剩食，看會不會超賣。
先在另一個終端機啟動後端（uvicorn app.main:app），再在 backend 資料夾執行：
    python -m tests.rush_test                         # 本系統：透過 API 下單 → 不會超賣
    python -m tests.rush_test --mode nolock           # 對照組①：不加鎖
    python -m tests.rush_test --mode one-sql          # 對照組②：鎖和計算寫在同一個 SQL
    python -m tests.rush_test --mode repeatable-read  # 對照組③：隔離層級改成 REPEATABLE READ
可調整：--qty 5（份數） --buyers 30（同時下單的請求數） --url http://localhost:8000
對照組直接連資料庫（因為 API 本身一定會正確加鎖）。測完會把測試訂單改成「商家取消」並停止該批次。"""
import argparse
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx
import psycopg

from app import config

BUYERS = ["ming", "hua", "yu", "ops", "staff"]  # seed_small.sql 裡不是 1 號店店員的帳號
DAY = (date.today() + timedelta(days=1)).isoformat()
MODES = {
    "api": "本系統：先 FOR UPDATE 鎖批次，再用另一個 SQL 算剩餘量",
    "nolock": "對照組①：不加鎖，先算剩幾份、夠就寫入",
    "one-sql": "對照組②：有 FOR UPDATE，但鎖和計算寫在同一個 SQL",
    "repeatable-read": "對照組③：鎖和計算分開，但隔離層級改成 REPEATABLE READ",
}
LEFT_SQL = """
    SELECT b.total_qty - COALESCE((SELECT SUM(c.quantity) FROM contain c
            JOIN orders o ON o.order_id = c.order_id
            WHERE c.batch_id = b.batch_id AND o.status IN ('待取餐', '已完成')), 0) AS left_qty
    FROM supply_batch b WHERE b.batch_id = %s"""


def login(api, name):
    r = api.post("/auth/login", json={"email": f"{name}@test.com", "password": "test1234"})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def rush_with_api(url, batch_id, headers_list):
    start = threading.Barrier(len(headers_list))

    def buy(headers):
        with httpx.Client(base_url=url, timeout=60) as c:
            start.wait()  # 所有執行緒同時出發
            r = c.post("/orders", headers=headers, json={"items": [{"batch_id": batch_id, "quantity": 1}]})
            return r.status_code, r.json().get("order_id")

    with ThreadPoolExecutor(len(headers_list)) as ex:
        return list(ex.map(buy, headers_list))


def rush_direct(batch_id, n, mode):
    """錯誤寫法的對照組：除了「怎麼鎖、怎麼算」，其他步驟和本系統一樣"""
    start = threading.Barrier(n)

    def buy(_):
        with psycopg.connect(config.DATABASE_URL, autocommit=True,
                             options="-c timezone=Asia/Taipei") as conn:
            start.wait()
            with conn.transaction():
                if mode == "repeatable-read":
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                if mode == "one-sql":
                    left = conn.execute(LEFT_SQL + " FOR UPDATE OF b", [batch_id]).fetchone()[0]
                else:
                    if mode == "repeatable-read":
                        conn.execute("SELECT 1 FROM supply_batch WHERE batch_id = %s FOR UPDATE", [batch_id])
                    left = conn.execute(LEFT_SQL, [batch_id]).fetchone()[0]
                time.sleep(0.05)  # 模擬處理時間（算價格、產生取餐碼…）
                if left < 1:
                    return 409, None
                code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
                oid = conn.execute("INSERT INTO orders (user_id, store_id, pickup_code) "
                                   "VALUES (5, 1, %s) RETURNING order_id", [code]).fetchone()[0]
                conn.execute("INSERT INTO contain VALUES (%s, %s, 1, 60)", [oid, batch_id])
                conn.execute("INSERT INTO status_log (order_id, seq_no, operator_id, status) "
                             "VALUES (%s, 1, 5, '待取餐')", [oid])
                return 200, oid

    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(buy, range(n)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--qty", type=int, default=5)
    p.add_argument("--buyers", type=int, default=30)
    p.add_argument("--mode", choices=list(MODES), default="api")
    args = p.parse_args()

    with httpx.Client(base_url=args.url, timeout=60) as api:
        owner = login(api, "owner")
        batch = {"total_qty": args.qty, "unit_price": 60, "member_price": None}
        batch_id = api.post("/merchant/stores/1/batches", headers=owner, json={
            **batch, "item_id": 1, "supply_date": DAY, "order_deadline": "19:30",
            "pickup_start": "20:00", "pickup_end": "21:00"}).json()["batch_id"]

        t0 = time.perf_counter()
        if args.mode == "api":
            tokens = {name: login(api, name) for name in BUYERS}
            results = rush_with_api(args.url, batch_id,
                                    [tokens[BUYERS[i % len(BUYERS)]] for i in range(args.buyers)])
        else:
            results = rush_direct(batch_id, args.buyers, args.mode)
        seconds = time.perf_counter() - t0

        rows = api.get("/merchant/stores/1/batches", headers=owner, params={"supply_date": DAY}).json()
        b = next(x for x in rows if x["batch_id"] == batch_id)
        sold = b["reserved"] + b["completed"]
        ok = [oid for code, oid in results if code == 200]
        print(f"\n【{MODES[args.mode]}】")
        print(f"  {args.buyers} 個請求同時搶批次 #{batch_id} 的 {args.qty} 份（{seconds:.2f} 秒）")
        print(f"  下單成功：{len(ok)} 筆　被拒絕（庫存不足）：{sum(c == 409 for c, _ in results)} 筆"
              f"　其他錯誤：{sum(c not in (200, 409) for c, _ in results)} 筆")
        verdict = "沒有超賣 ✓" if sold <= args.qty else f"超賣 {sold - args.qty} 份 ✗"
        print(f"  資料庫實際賣出：{sold} 份 / 供應 {args.qty} 份 → {verdict}")

        # 收拾：測試訂單改成商家取消（保留歷史），批次停止
        for oid in ok:
            api.post(f"/merchant/orders/{oid}/cancel", headers=owner, json={"reason": "搶購測試"})
        api.put(f"/merchant/batches/{batch_id}", headers=owner, json={**batch, "status": "停止"})


if __name__ == "__main__":
    main()
