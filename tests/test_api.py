"""功能測試（依檔案順序執行）。執行：在 backend 資料夾  python -m pytest -v
測試帳號都來自組員一的 seed_small.sql，密碼 test1234：
  ops 平台營運人員 / owner 管 1 號店 / staff 管 2 號店 / ming、yu 臺大學生 / hua 一般消費者"""
import ast
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import psycopg
import pytest

from app import config, db
from app.order_service import expire_overdue_orders
from tests.conftest import BACKEND, FUTURE, TAIPEI, TEST_URL, query


def available(client, h, batch_id):
    r = client.get(f"/batches/{batch_id}", headers=h["ming"])
    return r.json()["available"]


def order(client, headers, *items):
    return client.post("/orders", headers=headers,
                       json={"items": [{"batch_id": b, "quantity": q} for b, q in items]})


def today():
    return query("SELECT CURRENT_DATE::text AS d")[0]["d"]  # 資料庫的「今天」（臺灣時間）


def seed_batch(item_id=1, day=0, qty=10, price=60, deadline="19:30", start="20:00", end="21:00"):
    """直接寫資料庫建立批次：已截止、正在取餐、過去的批次 API 不讓下單，測試時間規則用這個。day = 距今天幾天"""
    return query("""INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, order_deadline,
                                              pickup_start, pickup_end, pickup_address)
                    VALUES (%s, CURRENT_DATE + %s::int, %s, %s, %s::time, %s::time, %s::time, '測試地址')
                    RETURNING batch_id""", [item_id, day, qty, price, deadline, start, end])[0]["batch_id"]


def seed_order(user_id, store_id, items, status="待取餐", day=0):
    """直接寫資料庫建立訂單＋明細＋狀態歷史（組員一的 trigger 一樣會檢查）。items = [(batch_id, 數量, 成交價)]
    回傳 (order_id, 取餐碼)；取餐碼 7 碼，不會和後端產生的 6 碼撞號"""
    code = "S" + secrets.token_hex(3).upper()
    oid = query("""INSERT INTO orders (user_id, store_id, order_time, pickup_code, status)
                   VALUES (%s, %s, CURRENT_DATE + %s::int + time '09:00', %s, %s) RETURNING order_id""",
                [user_id, store_id, day, code, status])[0]["order_id"]
    for batch_id, qty, price in items:
        query("INSERT INTO contain (order_id, batch_id, quantity, deal_price) VALUES (%s, %s, %s, %s)",
              [oid, batch_id, qty, price])
    query("""INSERT INTO status_log (order_id, seq_no, operator_id, change_time, status)
             VALUES (%s, 1, %s, CURRENT_DATE + %s::int + time '09:00', '待取餐')""", [oid, user_id, day])
    if status != "待取餐":
        reason = "測試" if status in ("消費者取消", "商家取消") else None
        query("""INSERT INTO status_log (order_id, seq_no, operator_id, change_time, status, reason, pickup_time)
                 VALUES (%s, 2, NULL, CURRENT_DATE + %s::int + time '21:00', %s, %s,
                         CASE WHEN %s THEN CURRENT_DATE + %s::int + time '20:30' END)""",
              [oid, day, status, reason, status == "已完成", day])
    return oid, code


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


# ---------------- 行為紀錄（MongoDB：格式和組員一的 search_log、view_log 相同）----------------
IPHONE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"}


def last_search(user_id):
    return db.search_log.find_one({"user_id": user_id}, sort=[("searched_at", -1)])


def last_view(user_id, batch_id):
    return db.view_log.find_one({"user_id": user_id, "batch_id": batch_id}, sort=[("viewed_at", -1)])


def test_search_view_order_logs(client, h, new_batch):
    bid = new_batch(qty=5, price=60, member_price=50)
    ming = {**h["ming"], **IPHONE}
    rows = client.get("/batches", params={"keyword": " 麵包 "}, headers=ming).json()
    row = next(r for r in rows if r["batch_id"] == bid)
    assert (row["unit_price"], row["member_price"], row["available"]) == (60, 50, 5)
    s = last_search(4)
    assert (s["keyword"], s["filters"], s["result_count"], s["device"]) == ("麵包", {}, len(rows), "mobile")

    assert client.get(f"/batches/{bid}", headers=ming).status_code == 200
    v = last_view(4, bid)
    assert v["session_id"] == s["session_id"]  # 搜尋和瀏覽在同一個工作階段
    assert (v["source"], v["search_keyword"], v["device"]) == ("search", "麵包", "mobile")
    assert (v["item_name"], v["store_name"], v["category"], v["price"]) == ("綜合麵包袋", "測試麵包坊", "麵包糕點", 60)
    assert (v["ordered"], v["order_id"]) == (False, None)

    oid = order(client, h["ming"], (bid, 1)).json()["order_id"]
    v = last_view(4, bid)
    assert (v["ordered"], v["order_id"]) == (True, oid)  # 下單後標記


def test_log_sources_and_filters(client, h, new_batch):
    bid = new_batch(qty=5)
    n = db.search_log.count_documents({})
    client.get("/batches", headers=h["hua"])                             # 首頁列表：沒有關鍵字，不算搜尋
    client.get("/batches", params={"category_id": 1}, headers=h["hua"])  # 只篩分類也不算
    assert db.search_log.count_documents({}) == n
    client.get(f"/batches/{bid}", headers=h["hua"])
    v = last_view(5, bid)
    assert (v["source"], v["search_keyword"], v["device"]) == ("home", None, "desktop")

    client.get("/batches", params={"store_id": 1}, headers=h["hua"])     # 店家頁
    client.get(f"/batches/{bid}", headers=h["hua"])
    assert last_view(5, bid)["source"] == "store_page"

    params = {"keyword": "便當", "category_id": 1, "store_id": 1, "supply_date": FUTURE}
    assert client.get("/batches", params=params, headers=h["hua"]).json() == []
    s = last_search(5)
    assert s["filters"] == {"category": "麵包糕點", "store_id": 1, "supply_date": FUTURE} and s["result_count"] == 0
    client.get(f"/batches/{bid}", headers=h["hua"])  # 不在剛才的搜尋結果裡 → 當作從首頁點進來
    assert last_view(5, bid)["source"] == "home"


def test_mark_ordered_rules(client, h, new_batch):
    b1, b2 = new_batch(item_id=1), new_batch(item_id=2, price=35)
    for b in (b1, b1, b2):  # 批次 1 看了兩次
        client.get(f"/batches/{b}", headers=h["yu"])
    oid = order(client, h["yu"], (b1, 1), (b2, 1)).json()["order_id"]
    assert sorted(v["batch_id"] for v in db.view_log.find({"order_id": oid})) == [b1, b2]  # 每個批次只標一筆
    first, second = db.view_log.find({"user_id": 6, "batch_id": b1}).sort("viewed_at", 1)
    assert second["ordered"] and not first["ordered"]  # 標最近看的那一筆

    # 超過 30 分鐘沒動作 → 新的工作階段，之前看過的不會被標
    db._sessions[6]["last"] -= db.SESSION_IDLE + timedelta(seconds=1)
    oid2 = order(client, h["yu"], (b1, 1)).json()["order_id"]
    assert db.view_log.count_documents({"order_id": oid2}) == 0
    assert db.view_log.find_one({"_id": first["_id"]})["ordered"] is False


def mongo_schemas():
    """組員一建集合時設定的 $jsonSchema，直接從 gen_behavior.py 讀出來（對方改規則，這裡也跟著變）"""
    source = (BACKEND / "database" / "data_generation" / "gen_behavior.py").read_text(encoding="utf-8")
    schemas = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "create_collection":
            validator = next(k.value for k in node.keywords if k.arg == "validator")
            schemas[ast.literal_eval(node.args[0])] = ast.literal_eval(validator)["$jsonSchema"]
    return schemas


BSON_TYPES = {"int": lambda v: type(v) is int and -2**31 <= v < 2**31, "long": lambda v: type(v) is int,
              "string": lambda v: isinstance(v, str), "object": lambda v: isinstance(v, dict),
              "date": lambda v: isinstance(v, datetime), "bool": lambda v: isinstance(v, bool),
              "null": lambda v: v is None}


def schema_errors(doc, schema):
    """mongomock 不會檢查 $jsonSchema，這裡自己檢查（組員一的規則只用到 required、bsonType、enum、minimum）"""
    assert set(schema) <= {"bsonType", "required", "properties"}, f"有沒檢查到的規則：{set(schema)}"
    errors = [f"缺少 {f}" for f in schema["required"] if f not in doc]
    for f, rule in schema["properties"].items():
        assert set(rule) <= {"bsonType", "enum", "minimum"}, f"{f} 有沒檢查到的規則：{set(rule)}"
        if f not in doc:
            continue
        types = [rule["bsonType"]] if isinstance(rule.get("bsonType"), str) else rule.get("bsonType", [])
        if types and not any(BSON_TYPES[t](doc[f]) for t in types):
            errors.append(f"{f} 應為 {types}：{doc[f]!r}")
        if "enum" in rule and doc[f] not in rule["enum"]:
            errors.append(f"{f} 只能是 {rule['enum']}：{doc[f]!r}")
        if "minimum" in rule and doc[f] < rule["minimum"]:
            errors.append(f"{f} 不能小於 {rule['minimum']}：{doc[f]!r}")
    return errors


def test_logs_pass_teammate_schema(client):
    schemas = mongo_schemas()
    assert set(schemas) == {"search_log", "view_log"}
    for name, schema in schemas.items():
        docs = list(getattr(db, name).find())
        assert docs, f"{name} 沒有資料可以檢查"
        bad = {str(d["_id"]): e for d in docs if (e := schema_errors(d, schema))}
        assert not bad, f"{name} 有文件會被 MongoDB 拒絕：{bad}"


def test_mongo_down_does_not_break_api(client, h, new_batch, monkeypatch, capsys):
    class Down:  # 任何操作都失敗的 MongoDB
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise RuntimeError("MongoDB 沒有開")
            return fail
    monkeypatch.setattr(db, "search_log", Down())
    monkeypatch.setattr(db, "view_log", Down())
    bid = new_batch(qty=2)
    assert client.get("/batches", params={"keyword": "麵包"}, headers=h["hua"]).status_code == 200
    assert client.get(f"/batches/{bid}", headers=h["hua"]).status_code == 200
    assert order(client, h["hua"], (bid, 1)).status_code == 200
    assert "行為紀錄略過" in capsys.readouterr().out


# ---------------- 瀏覽與下單 ----------------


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
    def pickup(who, code):
        return client.post("/merchant/stores/1/pickup", headers=h[who], json={"pickup_code": code})

    bid = new_batch(qty=5)
    o = order(client, h["hua"], (bid, 1)).json()
    listed = client.get("/merchant/stores/1/orders", params={"supply_date": FUTURE}, headers=h["owner"]).json()
    assert any(x["order_id"] == o["order_id"] and "pickup_code" not in x for x in listed)
    assert pickup("owner", "ZZZZZZ").status_code == 404
    assert pickup("staff", o["pickup_code"]).status_code == 403
    r = pickup("owner", o["pickup_code"])  # 後天才取餐 → 不能提早完成（計畫書 1.3.5(2)）
    assert r.status_code == 400 and "還沒到取餐時間" in r.json()["detail"]

    # 正在取餐時段內：今天 00:00～23:59:59.999999（已截止，API 不能下單 → 直接寫資料庫）
    now_batch = seed_batch(day=0, deadline="00:00", start="00:00", end="23:59:59.999999")
    oid, code = seed_order(4, 1, [(now_batch, 1, 60)])
    r = pickup("owner", code.lower())
    assert r.status_code == 200 and r.json()["order_id"] == oid
    last = client.get(f"/orders/{oid}", headers=h["ming"]).json()["history"][-1]
    assert last["status"] == "已完成" and last["pickup_time"] and last["operator"] == "陳店長"
    assert pickup("owner", code).status_code == 409  # 每張訂單只能確認一次

    _, late = seed_order(4, 1, [(seed_batch(day=-1), 1, 60)], day=-1)  # 昨天的取餐時段已經結束
    r = pickup("owner", late)
    assert r.status_code == 400 and "已超過取餐時間" in r.json()["detail"]

    o2 = order(client, h["hua"], (bid, 1)).json()["order_id"]
    assert client.post(f"/merchant/orders/{o2}/cancel", headers=h["owner"], json={"reason": "食材不足"}).status_code == 200
    assert client.get(f"/orders/{o2}", headers=h["ming"]).status_code == 404  # 別人的訂單看不到
    assert available(client, h, bid) == 4  # 1 份還在等取餐、1 份被商家取消（釋出）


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
    body = {"total_qty": 5, "unit_price": 55, "member_price": 50, "status": "開放"}
    assert client.put(f"/merchant/batches/{bid}", headers=h["owner"], json=body).status_code == 200  # 還沒人訂 → 可以改價
    order(client, h["ming"], (bid, 3))
    body["total_qty"] = 2
    r = client.put(f"/merchant/batches/{bid}", headers=h["owner"], json=body)
    assert r.status_code == 400 and "不能少於 3" in r.json()["detail"]
    assert client.put(f"/merchant/batches/{bid}", headers=h["staff"], json=body).status_code == 403
    for change in ({"unit_price": 60}, {"member_price": None}):  # 有訂單後單價固定（計畫書 1.3.4(4)）
        r = client.put(f"/merchant/batches/{bid}", headers=h["owner"], json={**body, "total_qty": 5, **change})
        assert r.status_code == 400 and "已經有訂單" in r.json()["detail"]
    body.update(total_qty=4, status="停止")  # 價格不變，只改數量、停止 → 可以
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


# ---------------- 計畫書 1.3、1.4 的規則與功能 ----------------
def test_search_by_price_and_pickup_time(client, h, new_batch):
    cheap = new_batch(item_id=1, price=40)                                          # 20:00–21:00
    member = new_batch(item_id=2, price=60, member_price=45, pickup_start="19:30")  # 19:30–21:00
    dear = new_batch(item_id=1, price=90)

    def found(who, **params):  # {batch_id: 這個人要付的價格}
        r = client.get("/batches", params={"supply_date": FUTURE, **params}, headers=h[who])
        assert r.status_code == 200, r.text
        return {x["batch_id"]: x["my_price"] for x in r.json()}

    got = found("ops", max_price=50)  # 一般消費者看原價
    assert cheap in got and member not in got and dear not in got
    got = found("ming", max_price=50)  # 臺大學生看臺大價
    assert got[cheap] == 40 and got[member] == 45 and dear not in got
    got = found("ming", min_price=80)
    assert dear in got and cheap not in got
    got = found("ming", pickup_to="19:45")  # 19:45 前就要拿 → 只有 19:30 開始的
    assert member in got and cheap not in got
    assert {cheap, member, dear} <= set(found("ming", pickup_from="20:30", pickup_to="22:00"))  # 時段有重疊就算
    assert set(found("ming", pickup_from="21:00")).isdisjoint({cheap, member, dear})  # 21:00 都結束了
    assert client.get("/batches", params={"min_price": 80, "max_price": 50}, headers=h["ming"]).status_code == 400
    assert client.get("/batches", params={"pickup_from": "20:00", "pickup_to": "19:00"}, headers=h["ming"]).status_code == 400
    assert dear in found("ming", max_price=10**12)  # 超過 int 範圍的上限也不會出錯

    client.get("/batches", params={"keyword": "麵包", "max_price": 50, "pickup_from": "19:00"}, headers=h["ming"])
    assert last_search(4)["filters"] == {"max_price": 50, "pickup_from": "19:00"}  # 篩選條件也記進 search_log


def test_consumer_cancel_until_pickup_start(client, h):
    # 已過預訂截止、還沒到取餐時間 → 還可以取消（計畫書 1.3.5(1)：取餐開始前）
    waiting = seed_batch(day=0, deadline="00:00", start="23:59:59", end="23:59:59.999999")
    oid, _ = seed_order(4, 1, [(waiting, 1, 60)])
    assert client.post(f"/orders/{oid}/cancel", headers=h["ming"], json={"reason": "臨時有事"}).status_code == 200
    started = seed_batch(day=0, deadline="00:00", start="00:00", end="23:59:59.999999")
    oid, _ = seed_order(4, 1, [(started, 1, 60)])
    r = client.post(f"/orders/{oid}/cancel", headers=h["ming"], json={"reason": "臨時有事"})
    assert r.status_code == 400 and "已經到取餐時間" in r.json()["detail"]


def test_merchant_store_info_and_slot_filter(client, h, new_batch):
    old = next(s for s in client.get("/merchant/stores", headers=h["owner"]).json() if s["store_id"] == 1)
    b_old = new_batch(qty=2)
    info = {"store_name": old["store_name"], "contact": "02-2363-9999", "address": "臺北市大安區新地址 9 號"}
    assert client.put("/merchant/stores/1", headers=h["staff"], json=info).status_code == 403  # 不是自己的店
    assert client.put("/merchant/stores/1", headers=h["owner"], json={**info, "status": "停用"}).status_code == 200
    now = next(s for s in client.get("/merchant/stores", headers=h["owner"]).json() if s["store_id"] == 1)
    assert (now["contact"], now["address"], now["status"]) == (info["contact"], info["address"], "營運中")  # 停用要找平台

    b_new = new_batch(qty=2, pickup_start="19:45")
    batches = client.get("/merchant/stores/1/batches", params={"supply_date": FUTURE}, headers=h["owner"]).json()
    address = {b["batch_id"]: b["pickup_address"] for b in batches}
    assert address[b_old] == old["address"] and address[b_new] == info["address"]  # 已刊登的批次地址不變
    slot = {"supply_date": FUTURE, "pickup_start": "19:45"}
    only = client.get("/merchant/stores/1/batches", params=slot, headers=h["owner"]).json()
    assert b_new in [b["batch_id"] for b in only] and all(b["pickup_start"] == "19:45:00" for b in only)
    oid = order(client, h["ming"], (b_new, 1)).json()["order_id"]
    rows = client.get("/merchant/stores/1/orders", params=slot, headers=h["owner"]).json()
    assert oid in [x["order_id"] for x in rows] and all(x["pickup_start"] == "19:45:00" for x in rows)
    client.put("/merchant/stores/1", headers=h["owner"], json={k: old[k] for k in ("store_name", "contact", "address")})


def test_admin_handles_batches_and_orders(client, h, new_batch):
    bid = new_batch(qty=5)
    listed = client.get("/admin/batches", params={"store_id": 1, "supply_date": FUTURE}, headers=h["ops"]).json()
    assert any(b["batch_id"] == bid and b["available"] == 5 for b in listed)
    stop = {"status": "停止"}
    assert client.put(f"/admin/batches/{bid}/status", headers=h["owner"], json=stop).status_code == 403
    assert client.put(f"/admin/batches/{bid}/status", headers=h["ops"], json=stop).status_code == 200
    assert order(client, h["ming"], (bid, 1)).status_code == 400  # 停止後不接受新訂單
    assert client.put(f"/admin/batches/{bid}/status", headers=h["ops"], json={"status": "開放"}).status_code == 200
    assert client.put("/admin/batches/999999/status", headers=h["ops"], json=stop).status_code == 404
    oid = order(client, h["ming"], (bid, 2)).json()["order_id"]

    found = client.get("/admin/orders", params={"user_id": 4, "status": "待取餐"}, headers=h["ops"]).json()
    assert oid in [x["order_id"] for x in found]
    assert all(x["user_id"] == 4 and x["status"] == "待取餐" and "pickup_code" not in x for x in found)
    assert all(x["supply_date"] == today() for x in client.get("/admin/orders", headers=h["ops"]).json())  # 預設今天

    r = client.post(f"/admin/orders/{oid}/cancel", headers=h["ops"], json={"reason": "店家臨時停電"})
    assert r.status_code == 200
    last = client.get(f"/orders/{oid}", headers=h["ming"]).json()["history"][-1]
    assert (last["status"], last["operator"], last["reason"]) == ("商家取消", "王營運", "店家臨時停電")  # 記實際操作者
    assert client.post(f"/admin/orders/{oid}/cancel", headers=h["ops"], json={"reason": "x"}).status_code == 409
    assert client.post("/admin/orders/999999/cancel", headers=h["ops"], json={"reason": "x"}).status_code == 404
    assert available(client, h, bid) == 5  # 取消 → 份數釋出


@pytest.fixture(scope="module")
def history(client):
    """400 天前（第 1 天）、399 天前（第 2 天）的歷史資料，李小明（user 4）下的單：
      1 號店：批次 A 綜合麵包袋 10 份、C 起司貝果 4 份（第 1 天），B 綜合麵包袋 5 份（第 2 天）
      2 號店：批次 D 雞腿便當 6 份（第 1 天）"""
    a = seed_batch(item_id=1, day=-400, qty=10, price=60)
    c = seed_batch(item_id=2, day=-400, qty=4, price=35)
    b = seed_batch(item_id=1, day=-399, qty=5, price=60)
    d = seed_batch(item_id=3, day=-400, qty=6, price=70, deadline="19:00", start="19:30", end="20:30")
    o = {"O1": seed_order(4, 1, [(a, 2, 60)], "已完成", day=-400)[0],
         "O2": seed_order(4, 1, [(a, 1, 60)], "消費者取消", day=-400)[0],
         "O3": seed_order(4, 1, [(a, 3, 60)], "逾時未取", day=-400)[0],
         "O4": seed_order(4, 1, [(a, 1, 60), (c, 2, 35)], "已完成", day=-400)[0],
         "O5": seed_order(4, 1, [(b, 1, 60)], "商家取消", day=-399)[0],
         "O6": seed_order(4, 1, [(b, 2, 60)], "已完成", day=-399)[0],
         "O7": seed_order(4, 2, [(d, 1, 70)], "逾時未取", day=-400)[0]}
    days = query("SELECT (CURRENT_DATE - 400)::text AS d1, (CURRENT_DATE - 399)::text AS d2")[0]
    return {"day1": days["d1"], "day2": days["d2"], **o}


def test_order_history_by_date(client, h, history):
    both = {"date_from": history["day1"], "date_to": history["day2"]}
    got = client.get("/orders/mine", params=both, headers=h["ming"]).json()
    assert {x["order_id"] for x in got} == {history[f"O{i}"] for i in range(1, 8)}
    got = client.get("/orders/mine", params={"date_from": history["day2"], "date_to": history["day2"],
                                             "status": "已完成"}, headers=h["ming"]).json()
    assert [x["order_id"] for x in got] == [history["O6"]]
    bad = {"date_from": history["day2"], "date_to": history["day1"]}
    assert client.get("/orders/mine", params=bad, headers=h["ming"]).status_code == 400


def test_merchant_summary(client, h, history):
    both = {"date_from": history["day1"], "date_to": history["day2"]}
    r = client.get("/merchant/stores/1/summary", params=both, headers=h["owner"])
    assert r.status_code == 200, r.text
    items = {x["item_id"]: x for x in r.json()["items"]}
    assert set(items) == {1, 2}  # 2 號店的雞腿便當不算進來

    def pick(x):
        return (x["batches"], x["supplied_qty"], x["completed_qty"], x["cancelled_qty"],
                x["expired_qty"], x["pending_qty"], x["revenue"])
    assert pick(items[1]) == (2, 15, 5, 2, 3, 0, 300)  # 金額只算已完成：(2+1+2) 份 × 60
    assert pick(items[2]) == (1, 4, 2, 0, 0, 0, 70)
    assert r.json()["total"]["revenue"] == 370 and r.json()["total"]["supplied_qty"] == 19
    assert client.get("/merchant/stores/1/summary", headers=h["staff"]).status_code == 403  # 不是自己的店
    d = client.get("/merchant/stores/1/summary", headers=h["owner"]).json()  # 預設：到今天為止 7 天
    assert d["date_to"] == today()
    assert (date.fromisoformat(d["date_to"]) - date.fromisoformat(d["date_from"])).days == 6
    bad = {"date_from": history["day2"], "date_to": history["day1"]}
    assert client.get("/merchant/stores/1/summary", params=bad, headers=h["owner"]).status_code == 400


def test_admin_overview(client, h, history):
    both = {"date_from": history["day1"], "date_to": history["day2"]}
    r = client.get("/admin/overview", params=both, headers=h["ops"])
    assert r.status_code == 200, r.text
    rows = {(x["supply_date"], x["store_id"]): x for x in r.json()["rows"]}

    def pick(x):
        return (x["batches"], x["supplied_qty"], x["completed_qty"], x["orders"], x["completed_orders"],
                x["cancelled_orders"], x["expired_orders"])
    assert pick(rows[(history["day1"], 1)]) == (2, 14, 5, 4, 2, 1, 1)
    assert pick(rows[(history["day2"], 1)]) == (1, 5, 2, 2, 1, 1, 0)
    assert pick(rows[(history["day1"], 2)]) == (1, 6, 0, 1, 0, 0, 1)
    assert len(rows) == 3
    only2 = client.get("/admin/overview", params={**both, "store_id": 2}, headers=h["ops"]).json()["rows"]
    assert [(x["supply_date"], x["store_id"]) for x in only2] == [(history["day1"], 2)]
    assert client.get("/admin/overview", headers=h["owner"]).status_code == 403
    found = client.get("/admin/orders", params={**both, "store_id": 2}, headers=h["ops"]).json()
    assert [x["order_id"] for x in found] == [history["O7"]]


def test_create_store_needs_manager(client, h):
    body = {"store_name": "新開的店", "contact": "02-1234-5678", "address": "臺北市大安區新生南路 1 號"}
    assert client.post("/admin/stores", headers=h["ops"], json=body).status_code == 422  # 沒指定商家人員
    r = client.post("/admin/stores", headers=h["ops"], json={**body, "manager_user_id": 4})
    assert r.status_code == 400 and "不是商家人員" in r.json()["detail"]  # trigger 擋 → 店家也不會建立
    assert all(s["store_name"] != "新開的店" for s in client.get("/admin/stores", headers=h["ops"]).json())
    sid = client.post("/admin/stores", headers=h["ops"], json={**body, "manager_user_id": 3}).json()["store_id"]
    store = next(s for s in client.get("/admin/stores", headers=h["ops"]).json() if s["store_id"] == sid)
    assert store["manager_count"] == 1
    # 停用的店也要至少一位商家人員（停用後還要處理未結訂單，計畫書 1.3.6）
    assert client.put(f"/admin/stores/{sid}", headers=h["ops"], json={**body, "status": "停用"}).status_code == 200
    r = client.post(f"/admin/stores/{sid}/managers/3/revoke", headers=h["ops"])
    assert r.status_code == 400 and "只剩這位" in r.json()["detail"]


def test_traded_item_keeps_category(client, h):
    # 計畫書 1.3.6：名稱與說明可以修正，但已有交易的品項不能改作另一種餐點（不能改分類）
    item = next(x for x in client.get("/merchant/stores/1/items", headers=h["owner"]).json() if x["item_id"] == 1)
    body = {k: item[k] for k in ("category_id", "item_name", "description", "reminder", "photo", "status")}
    r = client.put("/merchant/items/1", headers=h["owner"], json={**body, "category_id": 2})
    assert r.status_code == 400 and "已經有交易" in r.json()["detail"]
    assert client.put("/merchant/items/1", headers=h["owner"],
                      json={**body, "description": "修正後的說明"}).status_code == 200  # 改說明可以
    client.put("/merchant/items/1", headers=h["owner"], json=body)

    new = client.post("/merchant/stores/1/items", headers=h["owner"],
                      json={**body, "item_name": "還沒賣過的品項"}).json()["item_id"]
    assert client.put(f"/merchant/items/{new}", headers=h["owner"],
                      json={**body, "item_name": "還沒賣過的品項", "category_id": 2}).status_code == 200


def test_no_cancel_after_pickup_end(client, h):
    # 計畫書 1.3.5(3)：取餐結束還沒完成 → 系統記為逾時未取。逾時處理還沒跑到之前，商家、平台也不能改成商家取消
    late = seed_batch(day=-1)  # 昨天 20:00–21:00
    oid, _ = seed_order(4, 1, [(late, 1, 60)])
    for who, url in (("owner", f"/merchant/orders/{oid}/cancel"), ("ops", f"/admin/orders/{oid}/cancel")):
        r = client.post(url, headers=h[who], json={"reason": "客人沒來"})
        assert r.status_code == 400 and "已超過取餐時間" in r.json()["detail"], (who, r.text)
    expire_overdue_orders()
    log = query("SELECT status, operator_id FROM status_log WHERE order_id = %s ORDER BY seq_no", [oid])
    assert [(x["status"], x["operator_id"]) for x in log] == [("待取餐", 4), ("逾時未取", None)]

    now = seed_batch(day=0, deadline="00:00", start="00:00", end="23:59:59.999999")  # 正在取餐時段
    oid, _ = seed_order(4, 1, [(now, 1, 60)])
    assert client.post(f"/merchant/orders/{oid}/cancel", headers=h["owner"],
                       json={"reason": "臨時無法供餐"}).status_code == 200  # 取餐結束前，商家還是可以取消


def test_order_lists_are_paged(client, h):
    # 訂單列表新到舊、一次最多 limit 筆，用 offset 看下一頁（不會默默只給前 200 筆）
    every = [x["order_id"] for x in client.get("/orders/mine", params={"limit": 500}, headers=h["ming"]).json()]
    assert len(every) >= 4
    first = client.get("/orders/mine", params={"limit": 2}, headers=h["ming"]).json()
    second = client.get("/orders/mine", params={"limit": 2, "offset": 2}, headers=h["ming"]).json()
    assert [x["order_id"] for x in first + second] == every[:4]
    for bad in ({"limit": 0}, {"limit": 501}, {"offset": -1}):
        assert client.get("/orders/mine", params=bad, headers=h["ming"]).status_code == 422
    admin = client.get("/admin/orders", params={"user_id": 4, "limit": 3}, headers=h["ops"]).json()
    assert [x["order_id"] for x in admin] == every[:3]
    store = client.get("/merchant/stores/1/orders", params={"limit": 1}, headers=h["owner"])
    assert store.status_code == 200 and len(store.json()) <= 1


def test_required_text_cannot_be_blank(client, h):
    # 計畫書 1.3.2：品項要有名稱、內容說明、保存或食用提醒；1.3.5(1)：取消要有原因。只有空白也不行
    item = {"category_id": 1, "item_name": "測試品項", "description": "說明", "reminder": "當日食用"}
    for field in ("item_name", "description", "reminder"):
        for blank in ("", "   "):
            r = client.post("/merchant/stores/1/items", headers=h["owner"], json={**item, field: blank})
            assert r.status_code == 422, (field, blank, r.text)
    assert client.post("/merchant/stores/1/items", headers=h["owner"],
                       json={**item, "item_name": "  前後有空白  "}).status_code == 200
    names = [x["item_name"] for x in client.get("/merchant/stores/1/items", headers=h["owner"]).json()]
    assert "前後有空白" in names  # 前後空白會去掉
    assert client.post("/orders/1/cancel", headers=h["ming"], json={"reason": "   "}).status_code == 422


def wait_until_blocked(timeout=5.0):
    """等到測試資料庫裡有交易在「等鎖」為止（證明後端那個請求真的在排隊）"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if query("""SELECT count(*) AS n FROM pg_stat_activity
                    WHERE datname = current_database() AND wait_event_type = 'Lock'""")[0]["n"]:
            return True
        time.sleep(0.05)
    return False


def run_while_holding(statements, call):
    """開一個交易執行 statements（模擬另一位營運人員做到一半），同時在背景呼叫 API；
    確認 API 在等這個交易的鎖之後才 COMMIT，回傳 API 的結果"""
    conn = psycopg.connect(TEST_URL, options=TAIPEI)
    pool = ThreadPoolExecutor(1)
    try:
        for sql, params in statements:
            conn.execute(sql, params)
        future = pool.submit(call)
        blocked = wait_until_blocked()
        conn.commit()
    finally:
        conn.close()  # 沒 COMMIT 的話關閉連線 = ROLLBACK，鎖一定會放開，測試不會卡住
    result = future.result(timeout=10)
    pool.shutdown()
    assert blocked, "API 沒有等鎖：撤銷角色和授權店家可能同時通過"
    return result


def test_role_revoke_and_grant_wait_for_each_other(client, h):
    # 計畫書 1.3.1：每家店至少一位商家人員。撤銷某人的商家人員角色和授權他管店同時發生時，兩邊要排隊
    assert client.post("/admin/users/6/roles", headers=h["ops"], json={"role": "商家人員"}).status_code == 200

    # ① 新增店家（授權黃小雨）做到一半 → 撤銷她的角色要等；之後看得到這家店只有她 → 擋下
    sid = query("SELECT nextval(pg_get_serial_sequence('store', 'store_id')) AS id")[0]["id"]
    r = run_while_holding([
        ("SELECT 1 FROM users WHERE user_id = 6 FOR SHARE", None),
        ("INSERT INTO store (store_id, store_name, contact, address) VALUES (%s, '排隊測試店', '02-0000-0000', '測試地址')", [sid]),
        ("INSERT INTO manage (user_id, store_id) VALUES (6, %s)", [sid]),
        ("INSERT INTO manage_period (user_id, store_id) VALUES (6, %s)", [sid]),
    ], lambda: client.post("/admin/users/6/roles/revoke", headers=h["ops"], json={"role": "商家人員"}))
    assert r.status_code == 400 and "只剩這位" in r.json()["detail"]

    # ② 撤銷她的角色做到一半（店家另有林店員）→ 授權她管 2 號店要等；之後 trigger 發現她不是商家人員 → 擋下
    assert client.post(f"/admin/stores/{sid}/managers", headers=h["ops"], json={"user_id": 3}).status_code == 200
    r = run_while_holding([
        ("SELECT 1 FROM users WHERE user_id = 6 FOR NO KEY UPDATE", None),
        ("UPDATE user_role SET revoked_at = now() WHERE user_id = 6 AND role = '商家人員' AND revoked_at IS NULL", None),
    ], lambda: client.post("/admin/stores/2/managers", headers=h["ops"], json={"user_id": 6}))
    assert r.status_code == 400 and "不是商家人員" in r.json()["detail"]
    assert query("SELECT count(*) AS n FROM active_manage WHERE user_id = 6")[0]["n"] == 0
    stores = {s["store_id"]: s["manager_count"] for s in client.get("/admin/stores", headers=h["ops"]).json()}
    assert stores[sid] == 1 and stores[2] >= 1

