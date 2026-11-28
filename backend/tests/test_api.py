"""功能測試（依檔案順序執行）。執行：在 backend 資料夾  python -m pytest -v
測試帳號都來自組員一的 seed_small.sql，密碼 test1234：
  ops 平台營運人員 / owner 管 1 號店 / staff 管 2 號店 / ming、yu 臺大學生 / hua 一般消費者"""
import threading
from concurrent.futures import ThreadPoolExecutor

from app import config, db
from app.order_service import expire_overdue_orders
from tests.conftest import FUTURE, query


def available(client, h, batch_id):
    r = client.get(f"/batches/{batch_id}", headers=h["ming"])
    return r.json()["available"]


def order(client, headers, *items):
    return client.post("/orders", headers=headers,
                       json={"items": [{"batch_id": b, "quantity": q} for b, q in items]})


# ---------------- 帳號與權限 ----------------
def test_login_and_profile(client, h):
    me = client.get("/me", headers=h["owner"]).json()
    assert set(me["roles"]) == {"消費者", "商家人員"}
    assert [s["store_id"] for s in me["managed_stores"]] == [1]
    assert client.get("/me", headers=h["ming"]).json()["ntu_identity"] == "學生"
    assert client.post("/auth/login", json={"email": "ming@test.com", "password": "wrong"}).status_code == 401


def test_register_change_password(client):
    r = client.post("/auth/register", json={"user_name": "新同學", "email": "new@test.com", "password": "abcd1234"})
    assert r.status_code == 200 and r.json()["roles"] == ["消費者"]
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    dup = client.post("/auth/register", json={"user_name": "x", "email": "new@test.com", "password": "abcd1234"})
    assert dup.status_code == 409 and "已經註冊" in dup.json()["detail"]
    assert client.put("/me/password", headers=headers,
                      json={"old_password": "wrong", "new_password": "zzzz9999"}).status_code == 400
    assert client.put("/me/password", headers=headers,
                      json={"old_password": "abcd1234", "new_password": "zzzz9999"}).status_code == 200
    assert client.post("/auth/login", json={"email": "new@test.com", "password": "zzzz9999"}).status_code == 200


def test_role_permissions(client, h):
    assert client.get("/me").status_code == 401                                   # 沒登入
    assert client.get("/merchant/stores", headers=h["ming"]).status_code == 403   # 消費者不能用商家功能
    assert client.get("/admin/users", headers=h["owner"]).status_code == 403      # 商家不能用營運功能
    assert client.get("/merchant/stores/1/items", headers=h["staff"]).status_code == 403  # 不是自己的店


# ---------------- 瀏覽與下單 ----------------
def test_browse_and_behavior_log(client, h, new_batch):
    bid = new_batch(qty=5, price=60, member_price=50)
    rows = client.get("/batches", params={"keyword": "麵包"}, headers=h["ming"]).json()
    row = next(r for r in rows if r["batch_id"] == bid)
    assert (row["unit_price"], row["member_price"], row["available"]) == (60, 50, 5)
    assert client.get(f"/batches/{bid}", headers=h["ming"]).status_code == 200
    types = {d["type"] for d in db.behavior_logs.find({"user_id": 4})}
    assert {"search", "view"} <= types


def test_order_price_by_identity(client, h, new_batch):
    bid = new_batch(qty=5, price=60, member_price=50)
    r1 = order(client, h["ming"], (bid, 2))  # 臺大學生 → 優惠價
    r2 = order(client, h["hua"], (bid, 1))   # 一般消費者 → 原價
    assert r1.status_code == 200 and r1.json()["total"] == 100
    assert r2.status_code == 200 and r2.json()["total"] == 60
    assert available(client, h, bid) == 2
    mine = client.get("/orders/mine", headers=h["ming"]).json()
    assert mine[0]["items"][0]["deal_price"] == 50 and mine[0]["status"] == "待取餐"


def test_rollback_whole_order(client, h, new_batch):
    b1, b2 = new_batch(item_id=1, qty=5), new_batch(item_id=2, qty=1, price=35)
    before = query("SELECT count(*) AS n FROM orders")[0]["n"]
    r = order(client, h["ming"], (b1, 2), (b2, 2))  # 第二項不夠 → 整張訂單都不能成立
    assert r.status_code == 409 and "只剩 1 份" in r.json()["detail"]
    assert query("SELECT count(*) AS n FROM orders")[0]["n"] == before
    assert available(client, h, b1) == 5


def test_order_rules(client, h, new_batch):
    b1 = new_batch(item_id=1)
    b_other_store = new_batch(store_id=2, item_id=3, price=70, who="staff")
    b_other_slot = new_batch(item_id=2, price=35, pickup_start="19:45")
    assert "同一家店" in order(client, h["ming"], (b1, 1), (b_other_store, 1)).json()["detail"]
    r = order(client, h["owner"], (b1, 1))  # 商家人員向自己的店下單 → trigger 擋
    assert r.status_code == 400 and "不能向自己的店家下單" in r.json()["detail"]
    r = order(client, h["ming"], (b1, 1), (b_other_slot, 1))  # 不同取餐時段 → trigger 擋
    assert r.status_code == 400 and "取餐時段必須相同" in r.json()["detail"]
    assert order(client, h["ming"], (1, 1)).status_code == 400  # 昨天、已停止的批次
    assert order(client, h["ming"], (999999, 1)).status_code == 404
    assert order(client, h["ming"], (b1, 0)).status_code == 422


# ---------------- 訂單狀態 ----------------
def test_cancel_releases_stock(client, h, new_batch):
    bid = new_batch(qty=3)
    oid = order(client, h["ming"], (bid, 3)).json()["order_id"]
    assert available(client, h, bid) == 0
    assert order(client, h["yu"], (bid, 1)).status_code == 409
    assert client.post(f"/orders/{oid}/cancel", headers=h["ming"], json={"reason": ""}).status_code == 422
    assert client.post(f"/orders/{oid}/cancel", headers=h["yu"], json={"reason": "x"}).status_code == 404
    assert client.post(f"/orders/{oid}/cancel", headers=h["ming"], json={"reason": "臨時有事"}).status_code == 200
    assert available(client, h, bid) == 3  # 取消 → 份數自動釋出
    assert client.post(f"/orders/{oid}/cancel", headers=h["ming"], json={"reason": "再取消"}).status_code == 409
    history = client.get(f"/orders/{oid}", headers=h["ming"]).json()["history"]
    assert [x["status"] for x in history] == ["待取餐", "消費者取消"] and history[1]["reason"] == "臨時有事"


def test_pickup_and_merchant_cancel(client, h, new_batch):
    bid = new_batch(qty=5)
    o = order(client, h["hua"], (bid, 1)).json()
    listed = client.get("/merchant/stores/1/orders", params={"supply_date": FUTURE}, headers=h["owner"]).json()
    assert any(x["order_id"] == o["order_id"] and "pickup_code" not in x for x in listed)
    assert client.post("/merchant/stores/1/pickup", headers=h["owner"], json={"pickup_code": "ZZZZZZ"}).status_code == 404
    assert client.post("/merchant/stores/1/pickup", headers=h["staff"], json={"pickup_code": o["pickup_code"]}).status_code == 403
    r = client.post("/merchant/stores/1/pickup", headers=h["owner"], json={"pickup_code": o["pickup_code"].lower()})
    assert r.status_code == 200
    last = client.get(f"/orders/{o['order_id']}", headers=h["hua"]).json()["history"][-1]
    assert last["status"] == "已完成" and last["pickup_time"] and last["operator"] == "陳店長"
    assert client.post("/merchant/stores/1/pickup", headers=h["owner"], json={"pickup_code": o["pickup_code"]}).status_code == 409

    o2 = order(client, h["hua"], (bid, 1)).json()["order_id"]
    assert client.post(f"/merchant/orders/{o2}/cancel", headers=h["owner"], json={"reason": "食材不足"}).status_code == 200
    assert client.get(f"/orders/{o2}", headers=h["ming"]).status_code == 404  # 別人的訂單看不到
    assert available(client, h, bid) == 4  # 1 份已取走、1 份被商家取消（釋出）


def test_timeout_job(client):
    # 模擬昨天的訂單沒來取（直接寫資料庫，因為 API 不能訂已截止的批次）
    query("""INSERT INTO orders (order_id, user_id, store_id, order_time, pickup_code, status)
             VALUES (500, 4, 2, CURRENT_DATE - 1 + time '18:00', 'TMOUT1', '待取餐');
             INSERT INTO contain VALUES (500, 2, 1, 70);
             INSERT INTO status_log (order_id, seq_no, operator_id, change_time, status)
             VALUES (500, 1, 4, CURRENT_DATE - 1 + time '18:00', '待取餐')""")
    assert expire_overdue_orders() >= 1
    assert expire_overdue_orders() == 0  # 再跑一次不會重複處理
    log = query("SELECT seq_no, status, operator_id FROM status_log WHERE order_id = 500 ORDER BY seq_no")
    assert [(x["seq_no"], x["status"], x["operator_id"]) for x in log] == [(1, "待取餐", 4), (2, "逾時未取", None)]


def test_batch_update_rules(client, h, new_batch):
    bid = new_batch(qty=5)
    order(client, h["ming"], (bid, 3))
    body = {"total_qty": 2, "unit_price": 60, "member_price": None, "status": "開放"}
    r = client.put(f"/merchant/batches/{bid}", headers=h["owner"], json=body)
    assert r.status_code == 400 and "不能少於 3" in r.json()["detail"]
    assert client.put(f"/merchant/batches/{bid}", headers=h["staff"], json=body).status_code == 403
    body.update(total_qty=4, status="停止")
    assert client.put(f"/merchant/batches/{bid}", headers=h["owner"], json=body).status_code == 200
    assert order(client, h["yu"], (bid, 1)).status_code == 400  # 已停止


# ---------------- 併行控制：多人同時搶購 ----------------
def test_concurrent_rush_no_oversell(client, h, new_batch):
    bid = new_batch(qty=5)
    buyers = ["ming", "hua", "yu", "ops", "staff"] * 6  # 30 個請求搶 5 份
    start = threading.Barrier(len(buyers))
    config.DEMO_LOCK_DELAY = 0.05  # 拉長每筆交易，讓請求一定會撞在一起

    def buy(who):
        start.wait()  # 30 個執行緒同時出發
        return order(client, h[who], (bid, 1)).status_code

    try:
        with ThreadPoolExecutor(len(buyers)) as pool:
            codes = list(pool.map(buy, buyers))
    finally:
        config.DEMO_LOCK_DELAY = 0
    assert codes.count(200) == 5 and codes.count(409) == 25
    sold = query("""SELECT SUM(c.quantity) AS n FROM contain c JOIN orders o ON o.order_id = c.order_id
                    WHERE c.batch_id = %s AND o.status IN ('待取餐', '已完成')""", [bid])[0]["n"]
    assert sold == 5


# ---------------- 臺大身分驗證 ----------------
def test_ntu_verification(client, h, new_batch):
    bad = client.post("/me/ntu/send-code", headers=h["hua"], json={"ntu_email": "hua@gmail.com", "identity": "學生"})
    assert bad.status_code == 422
    code = client.post("/me/ntu/send-code", headers=h["hua"],
                       json={"ntu_email": "b11000001@ntu.edu.tw", "identity": "學生"}).json()["dev_code"]
    assert client.post("/me/ntu/verify", headers=h["hua"], json={"code": "000000" if code != "000000" else "111111"}).status_code == 400
    assert client.post("/me/ntu/verify", headers=h["hua"], json={"code": code}).status_code == 200
    bid = new_batch(price=60, member_price=45)
    assert order(client, h["hua"], (bid, 1)).json()["total"] == 45  # 驗證後付優惠價


# ---------------- 平台營運人員 ----------------
def test_disable_account(client, h):
    assert client.put("/admin/users/6/status", headers=h["ops"], json={"status": "停用"}).status_code == 200
    assert client.post("/auth/login", json={"email": "yu@test.com", "password": "test1234"}).status_code == 403
    assert client.get("/me", headers=h["yu"]).status_code == 403  # 舊 token 也立刻失效
    assert client.put("/admin/users/6/status", headers=h["ops"], json={"status": "啟用"}).status_code == 200
    assert client.put("/admin/users/1/status", headers=h["ops"], json={"status": "停用"}).status_code == 400


def test_roles_and_store_managers(client, h):
    r = client.post("/admin/users/2/roles", headers=h["ops"], json={"role": "平台營運人員"})
    assert r.status_code == 400 and "不得同時擔任" in r.json()["detail"]  # 角色互斥（trigger）
    r = client.post("/admin/stores/1/managers/2/revoke", headers=h["ops"])
    assert r.status_code == 400 and "只剩這位" in r.json()["detail"]  # 店家不能沒人管

    # 讓張小華成為 1 號店的商家人員，再撤銷陳店長
    assert client.post("/admin/stores/1/managers", headers=h["ops"], json={"user_id": 5}).status_code == 400  # 還不是商家人員
    assert client.post("/admin/users/5/roles", headers=h["ops"], json={"role": "商家人員"}).status_code == 200
    assert client.post("/admin/stores/1/managers", headers=h["ops"], json={"user_id": 5}).status_code == 200
    assert client.post("/admin/stores/1/managers/2/revoke", headers=h["ops"]).status_code == 200
    assert client.get("/merchant/stores/1/items", headers=h["owner"]).status_code == 403  # 立刻失去權限
    assert client.get("/merchant/stores/1/items", headers=h["hua"]).status_code == 200
    history = client.get("/admin/stores/1/managers", headers=h["ops"]).json()
    assert any(x["user_id"] == 2 and x["revoked_at"] for x in history)  # 舊授權還在（歷史保留）

    # 撤銷張小華的商家人員角色：1 號店會沒人 → 擋；先把陳店長授權回來就可以
    assert client.post("/admin/users/5/roles/revoke", headers=h["ops"], json={"role": "商家人員"}).status_code == 400
    assert client.post("/admin/stores/1/managers", headers=h["ops"], json={"user_id": 2}).status_code == 200
    assert client.post("/admin/users/5/roles/revoke", headers=h["ops"], json={"role": "商家人員"}).status_code == 200
    assert query("SELECT count(*) AS n FROM active_manage WHERE user_id = 5")[0]["n"] == 0  # trigger 自動撤銷授權
