"""
MongoDB 行為資料生成：搜尋紀錄（search_log）與瀏覽紀錄（view_log）
------------------------------------------------------------
讀取 gen_data.py 產生的 data/*.csv，產生與訂單對得上的行為紀錄，寫入 MongoDB。
  ・每張訂單之前都有一段瀏覽（可能先搜尋），下單的品項 ordered = true
  ・另外產生「只看不買」的瀏覽與搜尋
  ・部分關鍵字平台上沒有賣（例如牛排、火鍋），搜尋結果為 0 筆

用法：
    pip install pymongo
    python gen_behavior.py data mongodb://localhost:27017 foodsave

時間以 UTC 存入 MongoDB（臺灣時間 −8 小時），查詢時用 timezone "+08:00" 轉回。
"""
import csv, os, sys, random, bisect
from datetime import datetime, date, time, timedelta, timezone
from collections import defaultdict
from pymongo import MongoClient, ASCENDING, DESCENDING

SEED = 20261201
SNAPSHOT = datetime(2026, 11, 30, 17, 0)
BROWSE_RATIO = 1.1            # 只看不買的工作階段數 ＝ 訂單數 × 此倍率
TW = timezone(timedelta(hours=8))
rnd = random.Random(SEED)

# 分類的通用關鍵字（搜尋這些字會找到整個分類）
CAT_KW = {
    "麵包": ["麵包", "烘焙"], "甜點蛋糕": ["甜點", "蛋糕"], "便當": ["便當"], "自助餐": ["自助餐", "餐盒"],
    "日式壽司": ["壽司", "日式"], "輕食沙拉": ["輕食", "健康餐"], "早餐飯糰": ["早餐"], "麵食": ["麵食"],
    "異國料理": ["異國料理"], "其他": ["小菜", "滷味"],
}
# 品項名稱裡的關鍵字（搜尋這些字會找到名稱含有該字的品項）
NAME_KW = ["乾麵", "涼麵", "水餃", "牛肉麵", "鍋燒", "鐵板麵", "義大利麵", "炒飯", "咖哩", "雞腿", "叉燒", "燒肉",
           "燒鴨", "油雞", "鮭魚", "鮪魚", "肉鬆", "千層", "布丁", "可頌", "可麗露", "巴斯克", "鹹派", "披薩", "焗烤",
           "飯捲", "沙拉飯", "吐司", "蛋餅", "飯糰", "豆皮壽司", "手卷", "丼", "素食", "雞胸", "抄手", "年糕", "蛋塔",
           "戚風", "紅豆", "菜飯", "魯肉飯", "豬耳朵", "皮蛋豆腐", "握壽司", "里肌"]
# 平台上沒有的需求（有人找、沒人賣）
UNMET = {"牛排": 10, "珍珠奶茶": 9, "火鍋": 8, "鹽酥雞": 7, "拉麵": 6, "滷肉飯": 5, "雞排": 5, "沙威瑪": 4,
         "水果": 3, "咖啡": 3, "生菜沙拉": 3, "豆漿": 2, "蘿蔔糕": 2, "麥當勞": 2, "鍋貼": 2}
# 註：平台上有「魯肉飯」，使用者搜尋「滷肉飯」卻找不到 → 可說明需要同義詞搜尋
VIEW_BOOST = {"甜點蛋糕": 1.8, "日式壽司": 1.5}   # 好看但較貴：瀏覽多、轉單少

def read(path, name):
    with open(os.path.join(path, name + ".csv"), encoding="utf-8") as f:
        return list(csv.reader(f))
def ts(s): return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
def utc(local): return local.replace(tzinfo=TW).astimezone(timezone.utc)
def between(a, b): return a + timedelta(seconds=int(rnd.random() * max((b - a).total_seconds(), 0)))

def main(data, uri, dbname):
    stores = {int(r[0]): r[1] for r in read(data, "store")}
    cats = {int(r[0]): r[1] for r in read(data, "category")}
    items = {int(r[0]): dict(id=int(r[0]), store=int(r[1]), cat=cats[int(r[2])], name=r[3]) for r in read(data, "meal_item")}
    batches, by_day = {}, defaultdict(list)
    for r in read(data, "supply_batch"):
        d = date.fromisoformat(r[2])
        ps = datetime.combine(d, time.fromisoformat(r[7]))
        b = dict(id=int(r[0]), item=items[int(r[1])], day=d, price=int(r[4]),
                 post=max(ps - timedelta(hours=4), datetime.combine(d, time(7))),
                 deadline=datetime.combine(d, time.fromisoformat(r[6])))
        batches[b["id"]] = b
        by_day[d].append(b)
    lines = defaultdict(list)
    for r in read(data, "contain"):
        lines[int(r[0])].append(int(r[1]))
    orders = [dict(id=int(r[0]), user=int(r[1]), time=ts(r[3])) for r in read(data, "orders")]
    reg = {int(r[0]): ts(r[2]) for r in read(data, "user_role") if r[1] == "消費者"}
    staff = {int(r[0]) for r in read(data, "user_role") if r[1] != "消費者"}
    n_orders = defaultdict(int)
    for o in orders: n_orders[o["user"]] += 1
    consumers = sorted([u for u in reg if u not in staff], key=lambda u: reg[u])
    regs = [reg[u] for u in consumers]
    cum, s = [], 0.0
    for u in consumers:
        s += 1 + n_orders[u] ** 0.7; cum.append(s)
    def pick_user(t):
        n = bisect.bisect_right(regs, t)
        x = rnd.random() * cum[n - 1]
        return consumers[bisect.bisect_left(cum, x, 0, n)]

    def keywords(it):
        return CAT_KW[it["cat"]] + [w for w in NAME_KW if w in it["name"]] * 3
    def matches(kw, b):
        it = b["item"]
        return kw in it["name"] or kw in CAT_KW[it["cat"]] or kw == stores[it["store"]]
    def open_at(t):
        return [b for b in by_day.get(t.date(), []) if b["post"] <= t < b["deadline"]]

    searches, views = [], []
    sid = 0
    def device(): return "mobile" if rnd.random() < 0.75 else "desktop"
    def new_search(u, sess, t, kw, dev, cand):
        flt = {}
        r = rnd.random()
        if r < 0.25: flt["category"] = rnd.choice(list(CAT_KW))
        elif r < 0.40: flt["campus_only"] = True
        elif r < 0.52: flt["max_price"] = rnd.choice([50, 80, 100, 150])
        res = [b for b in cand if matches(kw, b)
               and ("category" not in flt or b["item"]["cat"] == flt["category"])
               and ("campus_only" not in flt or b["item"]["store"] <= 5)
               and ("max_price" not in flt or b["price"] <= flt["max_price"])]
        doc = dict(user_id=u, session_id=sess, keyword=kw, filters=flt, result_count=len(res),
                   searched_at=utc(t), device=dev)
        searches.append(doc)
        return doc, res
    def view(u, sess, t, b, src, dev, search=None, order_id=None):
        it = b["item"]
        views.append(dict(user_id=u, session_id=sess, batch_id=b["id"], item_id=it["id"], item_name=it["name"],
                          store_id=it["store"], store_name=stores[it["store"]], category=it["cat"], price=b["price"],
                          source=src, search_keyword=search["keyword"] if search else None,
                          viewed_at=utc(t), duration_sec=int(rnd.lognormvariate(3.3, 0.7)), device=dev,
                          ordered=order_id is not None, order_id=order_id))

    # ---------- 1. 有下單的工作階段 ----------
    for o in orders:
        sid += 1; sess = f"S{sid:07d}"; dev = device()
        bs = [batches[b] for b in lines[o["id"]]]
        start = o["time"] - timedelta(minutes=rnd.randint(1, 15), seconds=rnd.randint(0, 59))
        t = max(start, bs[0]["post"])
        cand = open_at(t) or bs
        search = None
        if rnd.random() < 0.5:
            kw = rnd.choice(keywords(bs[0]["item"]))
            search, res = new_search(o["user"], sess, t, kw, dev, cand)
            if bs[0] not in res:      # 結果沒含這批（被篩選掉），就當作沒加篩選
                search["filters"] = {}
                search["result_count"] = sum(1 for b in cand if matches(kw, b))
        # 先看幾個別的品項
        others = [b for b in cand if b not in bs]
        for b in rnd.sample(others, min(len(others), rnd.choice([0, 0, 1, 1, 2, 3]))):
            t += timedelta(seconds=rnd.randint(10, 90))
            view(o["user"], sess, min(t, o["time"]), b, "search" if search and matches(search["keyword"], b) else "home", dev, search)
        for b in bs:
            t += timedelta(seconds=rnd.randint(10, 90))
            src = "search" if search else rnd.choice(["home", "home", "store_page"])
            view(o["user"], sess, min(t, o["time"] - timedelta(seconds=5)), b, src, dev, search if search else None, o["id"])

    # ---------- 2. 只看不買的工作階段 ----------
    days = sorted(by_day)
    day_w = [len(by_day[d]) for d in days]
    n_browse = int(len(orders) * BROWSE_RATIO)
    for _ in range(n_browse):
        d = rnd.choices(days, weights=day_w)[0]
        bs_day = by_day[d]
        ref = rnd.choice(bs_day)
        t = between(ref["post"], min(ref["deadline"], SNAPSHOT))
        if t >= SNAPSHOT: continue
        u = pick_user(t)
        cand = open_at(t)
        if not cand: continue
        sid += 1; sess = f"S{sid:07d}"; dev = device()
        if rnd.random() < 0.6:
            if rnd.random() < 0.22:
                kw = rnd.choices(list(UNMET), weights=list(UNMET.values()))[0]
            else:
                kw = rnd.choice(keywords(rnd.choice(bs_day)["item"]))
            search, res = new_search(u, sess, t, kw, dev, cand)
            pool, src = res, "search"
        else:
            search, pool, src = None, cand, None
        if not pool: continue
        w = [VIEW_BOOST.get(b["item"]["cat"], 1.0) for b in pool]
        k = min(len(pool), rnd.choice([1, 1, 2, 2, 3]))
        seen = set()
        for _ in range(k):
            b = rnd.choices(pool, weights=w)[0]
            if b["id"] in seen: continue
            seen.add(b["id"])
            t += timedelta(seconds=rnd.randint(10, 120))
            if t >= b["deadline"] or t >= SNAPSHOT: break
            view(u, sess, t, b, src or rnd.choice(["home", "home", "store_page"]), dev, search)

    # ---------- 寫入 MongoDB ----------
    db = MongoClient(uri)[dbname]
    for name in ("search_log", "view_log"):
        db.drop_collection(name)
    db.create_collection("search_log", validator={"$jsonSchema": {
        "bsonType": "object",
        "required": ["user_id", "session_id", "keyword", "filters", "result_count", "searched_at", "device"],
        "properties": {
            "user_id": {"bsonType": ["int", "long"]}, "session_id": {"bsonType": "string"},
            "keyword": {"bsonType": "string"}, "filters": {"bsonType": "object"},
            "result_count": {"bsonType": ["int", "long"], "minimum": 0},
            "searched_at": {"bsonType": "date"}, "device": {"enum": ["mobile", "desktop"]}}}})
    db.create_collection("view_log", validator={"$jsonSchema": {
        "bsonType": "object",
        "required": ["user_id", "session_id", "batch_id", "item_id", "store_id", "category", "source",
                     "viewed_at", "ordered"],
        "properties": {
            "user_id": {"bsonType": ["int", "long"]}, "batch_id": {"bsonType": ["int", "long"]},
            "item_id": {"bsonType": ["int", "long"]}, "store_id": {"bsonType": ["int", "long"]},
            "source": {"enum": ["search", "home", "store_page"]}, "viewed_at": {"bsonType": "date"},
            "duration_sec": {"bsonType": ["int", "long"], "minimum": 0},
            "ordered": {"bsonType": "bool"}, "order_id": {"bsonType": ["int", "long", "null"]}}}})
    searches.sort(key=lambda x: x["searched_at"]); views.sort(key=lambda x: x["viewed_at"])
    for name, docs in (("search_log", searches), ("view_log", views)):
        for i in range(0, len(docs), 20000):
            db[name].insert_many(docs[i:i + 20000], ordered=False)
    db.search_log.create_index([("keyword", ASCENDING), ("searched_at", DESCENDING)])
    db.search_log.create_index([("user_id", ASCENDING), ("searched_at", DESCENDING)])
    db.view_log.create_index([("item_id", ASCENDING), ("viewed_at", DESCENDING)])
    db.view_log.create_index([("user_id", ASCENDING), ("viewed_at", DESCENDING)])
    db.view_log.create_index([("session_id", ASCENDING)])
    print(f"search_log {db.search_log.count_documents({}):,} 筆")
    print(f"view_log   {db.view_log.count_documents({}):,} 筆（其中下單 {db.view_log.count_documents({'ordered': True}):,}）")

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data",
         sys.argv[2] if len(sys.argv) > 2 else "mongodb://localhost:27017",
         sys.argv[3] if len(sys.argv) > 3 else "foodsave")
