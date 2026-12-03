"""
校園周邊剩食預購平台：資料生成程式
------------------------------------------------------------
讀取「店家與品項價格整理表_v2.xlsx」，產生 12 張資料表的 CSV，
再由 load_data.sql（psql）匯入 PostgreSQL。

用法：
    pip install openpyxl bcrypt
    python gen_data.py 店家與品項價格整理表_v2.xlsx data

期間：2025/9/1（平台上線）～ END_DATE。學期中訂單多、寒暑假少。
所有帳號密碼都是 test1234（bcrypt 雜湊）。
固定亂數種子，每次執行結果相同。
"""
import csv, os, sys, random, math, string
from datetime import date, datetime, time, timedelta
from collections import defaultdict
import bcrypt
from openpyxl import load_workbook

# ================= 參數（可調整） =================
SEED          = 20261130
START_DATE    = date(2025, 9, 1)
END_DATE      = date(2026, 11, 30)
SNAPSHOT      = datetime.combine(END_DATE, time(17, 0))   # 視為「現在」的時間點
N_CONSUMERS   = 5000          # 一般消費者
NTU_RATIO     = 0.70          # 臺大師生比例
DEMAND_SCALE  = 1.8           # 訂單量倍率（調整總訂單數）
BCRYPT_ROUNDS = 8
PASSWORD      = b"test1234"

# 訂單結果比例（已過取餐時間的訂單）
OUTCOMES = [("已完成", 0.80), ("消費者取消", 0.10), ("逾時未取", 0.07), ("商家取消", 0.03)]
DISCOUNTS = [0.5, 0.55, 0.6, 0.65, 0.7]   # 惜食折扣

# ================= 學期與假期（依臺大 16 週學期制概估） =================
# (起, 迄, 需求係數, 說明)
PERIODS = [
    (date(2025, 9, 1),  date(2025, 12, 19), 1.00, "114-1 學期中"),
    (date(2025, 12, 20), date(2026, 1, 9),  0.75, "114-1 彈性學習週"),
    (date(2026, 1, 10), date(2026, 2, 22),  0.40, "寒假"),
    (date(2026, 2, 23), date(2026, 6, 12),  1.00, "114-2 學期中"),
    (date(2026, 6, 13), date(2026, 6, 26),  0.75, "114-2 彈性學習週"),
    (date(2026, 6, 27), date(2026, 9, 6),   0.40, "暑假"),
    (date(2026, 9, 7),  date(2026, 12, 31), 1.00, "115-1 學期中"),
]
EXAM_WEEKS = [(date(2025, 10, 20), date(2025, 10, 24)), (date(2025, 12, 8), date(2025, 12, 19)),
              (date(2026, 4, 13), date(2026, 4, 17)), (date(2026, 6, 1), date(2026, 6, 12)),
              (date(2026, 10, 26), date(2026, 10, 30))]
LUNAR_NEW_YEAR = (date(2026, 2, 15), date(2026, 2, 20))   # 多數店家休息

def season(d):
    f = next(p[2] for p in PERIODS if p[0] <= d <= p[1])
    if any(a <= d <= b for a, b in EXAM_WEEKS):
        f *= 1.15          # 考試週外食增加
    return f

# ================= 店家取餐時段（依營業時間設定） =================
# 每個時段：(取餐開始, 取餐結束)；預訂截止 = 取餐開始前 30 分鐘
WD, SAT, SUN = [0, 1, 2, 3, 4], [5], [6]
def T(s): return time(*map(int, s.split(":")))
SLOTS = {   # 店家編號: [(適用星期, [(開始, 結束), ...]), ...]
    1:  [(WD, [("19:00", "20:00")]), (SAT + SUN, [("18:00", "19:00")])],
    2:  [(WD, [("10:00", "11:00"), ("17:00", "18:00")])],
    3:  [(WD, [("13:00", "13:30"), ("18:00", "18:30")])],
    4:  [(WD + SAT + SUN, [("19:00", "20:00")])],
    5:  [(WD, [("13:20", "13:55"), ("19:00", "19:30")])],
    6:  [(WD + SAT + SUN, [("18:30", "19:30")])],
    7:  [(WD + SAT + SUN, [("14:45", "15:30"), ("19:30", "20:30")])],
    8:  [([2, 3, 4, 5, 6], [("18:30", "19:30")])],
    9:  [(WD + SAT + SUN, [("18:00", "19:00")])],
    10: [(WD + SAT, [("13:15", "14:00"), ("19:15", "20:00")])],
    11: [(WD + SAT + SUN, [("19:30", "20:30")])],
    12: [(WD, [("18:30", "19:30")])],
    13: [(WD + SAT + SUN, [("20:00", "21:00")])],
    14: [([0, 2, 3, 4, 5, 6], [("20:30", "21:30")])],
    15: [(WD + SAT + SUN, [("20:00", "21:00")])],
    16: [(WD, [("13:15", "14:00"), ("18:15", "19:00")]), (SAT, [("10:15", "11:00")])],
    17: [(WD, [("17:00", "18:00")]), (SAT, [("12:45", "13:30")])],
    18: [(WD, [("12:00", "13:00")])],
    19: [(WD + SAT + SUN, [("13:00", "13:30"), ("20:00", "20:30")])],
    20: [(WD + SAT + SUN, [("19:30", "20:30")])],
    21: [(WD + SAT + SUN, [("14:15", "15:00"), ("20:45", "21:30")])],
}
CAMPUS = {1, 2, 3, 4, 5}
# 各店人氣（影響每次上架份數）
POPULARITY = {1: 1.3, 2: 1.1, 3: 1.3, 4: 1.0, 5: 1.4, 6: 1.0, 7: 0.8, 8: 0.6, 9: 0.6, 10: 1.1, 11: 0.9,
              12: 0.8, 13: 1.0, 14: 0.9, 15: 1.0, 16: 1.0, 17: 0.9, 18: 1.0, 19: 0.8, 20: 0.8, 21: 0.8}
BASE_QTY = {"麵包": 6, "甜點蛋糕": 3, "便當": 5, "自助餐": 10, "日式壽司": 3, "輕食沙拉": 4,
            "早餐飯糰": 6, "麵食": 4, "異國料理": 4, "其他": 5}

# 品項下架、季節限定
DELISTED = {(2, "豚骨豬鍋燒麵"): date(2026, 6, 15), (7, "麻辣燻雞鹹派（4 吋）"): date(2026, 8, 1),
            (21, "辣炒年糕（大份）"): date(2026, 5, 1)}
SEASONAL = {(9, "微烤南瓜派"): {9, 10, 11}}

DESC = {
    "麵包": "當日現烤{n}，未售出的剩餘品項", "甜點蛋糕": "當日製作的{n}，品質完好",
    "便當": "{n}，當餐未售完的份量", "自助餐": "{n}，當餐菜色由店家搭配",
    "日式壽司": "當日現做{n}", "輕食沙拉": "{n}，當日製作", "早餐飯糰": "當日現做{n}",
    "麵食": "{n}，打包外帶", "異國料理": "{n}，當日製作", "其他": "{n}，預先滷製的小菜",
}
REMIND = {
    "麵包": "當日食用完畢，隔日請加熱", "甜點蛋糕": "需冷藏，請於取餐後 2 小時內冷藏",
    "便當": "當日食用完畢，食用前可加熱", "自助餐": "當日食用完畢", "日式壽司": "需冷藏，取餐後盡快食用",
    "輕食沙拉": "需冷藏，當日食用完畢", "早餐飯糰": "當日食用完畢", "麵食": "當日食用完畢",
    "異國料理": "當日食用完畢，食用前可加熱", "其他": "需冷藏，當日食用完畢",
}
CANCEL_USER = ["臨時有事無法取餐", "下錯品項", "行程改變", "時間來不及", "想改買其他店家"]
CANCEL_STORE = ["品項品質不佳，不宜販售", "店家臨時提早打烊", "盤點數量有誤", "設備故障"]

SURNAMES = "陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余盧梁趙顏柯翁魏孫戴"
GIVEN = "怡君雅婷家豪志明俊宏淑芬美玲建宏宗翰承恩宇軒子晴品妤柏翰冠宇思妤欣怡詠晴佳穎彥廷育瑄芷涵昱廷聖哲浩宇心妍若彤語涵"
SYLL = ["an", "bo", "chen", "da", "en", "fang", "guo", "hao", "hui", "jia", "jun", "kai", "lin", "ling", "mei",
        "min", "ning", "pei", "qing", "rui", "shu", "ting", "wei", "xin", "yan", "yi", "yu", "zhe", "zhi", "zi"]
DOMAINS = ["gmail.com"] * 6 + ["yahoo.com.tw", "hotmail.com", "outlook.com"]

# ================= 工具 =================
rnd = random.Random(SEED)
def dt(d, t): return datetime.combine(d, t)
def fmt(x): return "" if x is None else (x.strftime("%Y-%m-%d %H:%M:%S") if isinstance(x, datetime) else str(x))
def rand_between(a, b):
    s = (b - a).total_seconds()
    return a + timedelta(seconds=int(rnd.random() * max(s, 0)))
def round_price(x):
    return max(1, round(x)) if x < 40 else int(5 * round(x / 5))
def pw():
    return bcrypt.hashpw(PASSWORD, bcrypt.gensalt(BCRYPT_ROUNDS)).decode().replace("$2b$", "$2a$", 1)
def cname():
    return rnd.choice(SURNAMES) + "".join(rnd.sample(GIVEN, 2))

# ================= 讀 Excel =================
def read_xlsx(path):
    wb = load_workbook(path, read_only=True, data_only=True)
    stores = []
    for r in wb["店家清單"].iter_rows(min_row=2, values_only=True):
        if r[0]:
            stores.append(dict(id=int(r[0]), name=r[1], address=r[4], phone=r[5]))
    items = []
    for r in wb["品項價格"].iter_rows(min_row=2, values_only=True):
        if r[0] and r[2]:
            items.append(dict(store=int(r[0]), name=r[2], cat=r[3], price=int(r[4]),
                              member=int(r[5]) if r[5] not in (None, "") else None, note=r[11] or ""))
    cats = [r[0] for r in wb["分類"].iter_rows(min_row=2, values_only=True) if r[0]]
    return stores, items, cats

def main(xlsx, out):
    os.makedirs(out, exist_ok=True)
    stores, items, cats = read_xlsx(xlsx)
    store_by = {s["id"]: s for s in stores}
    W = {}   # table -> rows
    for t in ["users", "user_role", "ntu_member", "store", "manage", "manage_period", "category",
              "meal_item", "supply_batch", "orders", "contain", "status_log"]:
        W[t] = []

    # ---------- 店家、分類、品項 ----------
    for s in stores:
        W["store"].append([s["id"], s["name"], s["phone"], s["address"], "營運中"])
    cat_id = {c: i + 1 for i, c in enumerate(cats)}
    for c, i in cat_id.items():
        W["category"].append([i, c])
    items_by_store = defaultdict(list)
    for i, it in enumerate(items, 1):
        it["id"] = i
        key = (it["store"], it["name"])
        it["delist"] = DELISTED.get(key)
        it["months"] = SEASONAL.get(key)
        raw = "生食" in it["note"] or it["name"].startswith("生魚")
        desc = DESC[it["cat"]].format(n=it["name"])
        remind = "生食需冷藏，取餐後 1 小時內食用" if raw else REMIND[it["cat"]]
        status = "下架" if it["delist"] and it["delist"] <= END_DATE else "上架"
        W["meal_item"].append([i, it["store"], cat_id[it["cat"]], it["name"], desc, remind, "", status])
        items_by_store[it["store"]].append(it)

    # ---------- 帳號 ----------
    uid = 0
    used_email = set()
    def new_user(name, email, status="啟用"):
        nonlocal uid
        uid += 1
        assert email not in used_email
        used_email.add(email)
        W["users"].append([uid, name, pw(), email, status])
        return uid
    def role(u, r, g, rv=None):
        W["user_role"].append([u, r, fmt(g), fmt(rv)])

    LAUNCH = dt(date(2025, 8, 20), time(10, 0))
    # 平台營運人員
    ops = []
    for k in range(1, 5):
        u = new_user(cname(), f"ops{k}@test.com")
        role(u, "消費者", LAUNCH); ops.append(u)
    role(ops[0], "平台營運人員", LAUNCH)
    role(ops[1], "平台營運人員", LAUNCH)
    role(ops[2], "平台營運人員", LAUNCH)                                  # ops3 之後轉任商家人員
    role(ops[3], "平台營運人員", dt(date(2026, 2, 2), time(9)))          # 後來加入

    # 商家人員：每家店 A（店長，全程授權）＋ B（店員），部分店家有人事異動
    staff_periods = defaultdict(list)    # store -> [(user, start, end)]
    def grant(u, s, g, rv=None):
        W["manage_period"].append([u, s, fmt(g), fmt(rv)])
        staff_periods[s].append((u, g, rv or datetime.max))
    manage_pairs = set()
    for s in stores:
        sid = s["id"]
        g = LAUNCH + timedelta(days=rnd.randint(0, 8), hours=rnd.randint(0, 6))
        a = new_user(cname(), f"s{sid:02d}a@test.com")
        role(a, "消費者", g); role(a, "商家人員", g)
        manage_pairs.add((a, sid)); grant(a, sid, g + timedelta(minutes=5))
        b = new_user(cname(), f"s{sid:02d}b@test.com")
        gb = g + timedelta(days=rnd.randint(0, 20))
        role(b, "消費者", gb)
        if sid in (3, 6, 10, 13, 15, 19):          # 店員離職：角色與授權都撤銷（保留紀錄）
            rv = dt(date(2026, rnd.randint(2, 7), rnd.randint(1, 28)), time(21, 30))
            role(b, "商家人員", gb, rv)
            manage_pairs.add((b, sid)); grant(b, sid, gb + timedelta(minutes=5), rv)
            c = new_user(cname(), f"s{sid:02d}c@test.com")
            gc = rv + timedelta(days=rnd.randint(1, 10))
            role(c, "消費者", gc); role(c, "商家人員", gc)
            manage_pairs.add((c, sid)); grant(c, sid, gc + timedelta(minutes=5))
        else:
            role(b, "商家人員", gb)
            manage_pairs.add((b, sid)); grant(b, sid, gb + timedelta(minutes=5))
    # 跨店調動：12 號店店員 B 在 2026/4 改到 6 號店支援（角色不變，授權換店）
    u12b = None
    for row in W["manage_period"]:
        if row[1] == 12 and W["users"][row[0] - 1][3] == "s12b@test.com":
            u12b = row[0]; mv = dt(date(2026, 4, 1), time(9))
            row[3] = fmt(mv)
            staff_periods[12] = [(u, g, mv if u == u12b else e) for (u, g, e) in staff_periods[12]]
            manage_pairs.add((u12b, 6)); grant(u12b, 6, mv + timedelta(minutes=5))
            break
    # ops3：2026/3/1 卸任營運人員，3/2 起擔任 4 號店商家人員
    for row in W["user_role"]:
        if row[0] == ops[2] and row[1] == "平台營運人員":
            row[3] = fmt(dt(date(2026, 3, 1), time(18)))
    role(ops[2], "商家人員", dt(date(2026, 3, 2), time(9)))
    manage_pairs.add((ops[2], 4)); grant(ops[2], 4, dt(date(2026, 3, 2), time(9, 5)))
    for u, s in sorted(manage_pairs):
        W["manage"].append([u, s])
    staff_ids = {u for (u, s) in manage_pairs} | set(ops)

    # 一般消費者：註冊日期集中在學期初（上線、下學期開學、新生入學）
    days = [START_DATE + timedelta(d) for d in range((END_DATE - START_DATE).days + 1)]
    def reg_weight(d):
        w = season(d)
        if date(2025, 9, 1) <= d <= date(2025, 9, 21): w += 12
        if date(2026, 2, 23) <= d <= date(2026, 3, 8): w += 4
        if date(2026, 9, 7) <= d <= date(2026, 9, 27): w += 5
        return w
    rw = [reg_weight(d) for d in days]
    reg_days = sorted(rnd.choices(days, weights=rw, k=N_CONSUMERS))
    consumers = []   # dict(id, reg, ntu, verified, weight)
    used_ntu = set()
    demo = [("李小明", "ming@test.com", True), ("張小華", "hua@test.com", False), ("黃小雨", "yu@test.com", True)]
    for k, d in enumerate(reg_days):
        reg = dt(d, time(rnd.randint(8, 23), rnd.randint(0, 59), rnd.randint(0, 59)))
        if k < len(demo):
            name, email, ntu = demo[k]
        else:
            name = cname()
            while True:
                email = "".join(rnd.sample(SYLL, 2)) + str(rnd.randint(1, 9999)) + "@" + rnd.choice(DOMAINS)
                if email not in used_email: break
            ntu = rnd.random() < NTU_RATIO
        u = new_user(name, email)
        role(u, "消費者", reg)
        c = dict(id=u, reg=reg, ntu=ntu, verified=None,
                 weight=rnd.lognormvariate(0, 1.0) * (6 if k < len(demo) else 1))
        if ntu:
            ident = "教職員" if rnd.random() < 0.10 else "學生"
            while True:
                if ident == "學生":
                    p = rnd.choices("brd", weights=[70, 22, 8])[0]
                    ne = f"{p}{rnd.randint(10, 15)}{rnd.randint(0, 999999):06d}@ntu.edu.tw"
                else:
                    ne = "".join(rnd.sample(SYLL, 2)) + str(rnd.randint(1, 99)) + "@ntu.edu.tw"
                if k == 0: ne = "b12345678@ntu.edu.tw"
                if k == 2: ne = "r14345678@ntu.edu.tw"
                if ne not in used_ntu: break
            used_ntu.add(ne)
            late = rnd.random() < 0.2
            v = reg + (timedelta(days=rnd.randint(7, 120), hours=rnd.randint(0, 12)) if late
                       else timedelta(minutes=rnd.randint(2, 60 * 48)))
            if v <= SNAPSHOT:
                c["verified"] = v
                W["ntu_member"].append([u, ident, ne, fmt(v)])
            else:
                c["ntu"] = True   # 已是臺大師生但尚未驗證
        consumers.append(c)

    # 依註冊時間排序的抽樣池（臺大／非臺大），以累積權重二分搜尋
    import bisect
    pools = {}
    for flag in (True, False):
        lst = sorted([c for c in consumers if c["ntu"] == flag], key=lambda c: c["reg"])
        cum, s = [], 0.0
        for c in lst:
            s += c["weight"]; cum.append(s)
        pools[flag] = (lst, cum, [c["reg"] for c in lst])
    def pick_user(when, campus):
        flag = rnd.random() < (0.85 if campus else 0.66)
        lst, cum, regs = pools[flag]
        n = bisect.bisect_right(regs, when)
        if n == 0:
            lst, cum, regs = pools[not flag]; n = bisect.bisect_right(regs, when)
            if n == 0: return None
        x = rnd.random() * cum[n - 1]
        return lst[bisect.bisect_left(cum, x, 0, n)]

    def staff_at(sid, when):
        act = [u for (u, g, e) in staff_periods[sid] if g <= when < e]
        return rnd.choice(act)

    # ---------- 供應批次與訂單 ----------
    bid = oid = 0
    codes = set()
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    def new_code():
        while True:
            c = "".join(rnd.choices(alphabet, k=6))
            if c not in codes:
                codes.add(c); return c
    stat = defaultdict(int)
    for d in days:
        if d > END_DATE: break
        if LUNAR_NEW_YEAR[0] <= d <= LUNAR_NEW_YEAR[1]: continue
        f = season(d)
        for s in stores:
            sid = s["id"]
            slots = next((sl for wd, sl in SLOTS[sid] if d.weekday() in wd), None)
            if not slots: continue
            if sid in CAMPUS and f < 0.5 and sid in (3, 5) and rnd.random() < 0.5:
                continue                                  # 校內小吃部、自助餐寒暑假部分日子休息
            avail = [it for it in items_by_store[sid]
                     if not (it["delist"] and d >= it["delist"]) and not (it["months"] and d.month not in it["months"])]
            if not avail: continue
            for (ps, pe) in slots:
                ps, pe = T(ps), T(pe)
                dl = (dt(d, ps) - timedelta(minutes=30)).time()
                post = max(dt(d, ps) - timedelta(hours=4), dt(d, time(7, 0)))
                deadline = dt(d, dl)
                if post >= SNAPSHOT: continue              # 還沒上架
                k = min(len(avail), rnd.randint(3, 6))
                # 同一家店、同一天、同一時段的批次用同一個惜食折扣（另用獨立亂數，不影響其他資料）
                slot_disc = random.Random(f"{SEED}-{sid}-{d}-{ps}").choice(DISCOUNTS)
                chosen = rnd.sample(avail, k)
                supply = (0.55 + 0.45 * min(f, 1.0)) * POPULARITY[sid] * DEMAND_SCALE
                p_sell = min(0.97, max(0.3, rnd.gauss(0.45 + 0.42 * min(f, 1.1), 0.1)))
                if d.weekday() >= 5: p_sell *= 0.85
                open_now = d == END_DATE and deadline > SNAPSHOT
                batches = []
                for it in chosen:
                    qty = max(1, round(BASE_QTY[it["cat"]] * supply * rnd.uniform(0.5, 1.5)))
                    rnd.choice(DISCOUNTS)          # 保留原本的亂數呼叫，讓訂單等其他資料維持不變
                    disc = slot_disc
                    up = round_price(it["price"] * disc)
                    if it["member"] is not None:
                        mp = min(up, round_price(it["member"] * disc))
                    elif rnd.random() < (0.6 if sid in CAMPUS else 0.3):
                        mp = max(0, up - max(5 if up >= 40 else 2, round_price(up * 0.1)))
                    else:
                        mp = None
                    bid += 1
                    W["supply_batch"].append([bid, it["id"], d, qty, up, fmt(mp), dl.strftime("%H:%M"),
                                              ps.strftime("%H:%M"), pe.strftime("%H:%M"), s["address"],
                                              "開放" if open_now else "停止"])
                    sold = sum(rnd.random() < p_sell for _ in range(qty))
                    if open_now: sold = int(sold * 0.6)   # 今天還沒賣完
                    batches.append(dict(id=bid, up=up, mp=mp, left=sold))
                # 組成訂單（同一時段的批次可以放在同一張訂單）
                order_end = min(deadline, SNAPSHOT)
                while True:
                    live = [b for b in batches if b["left"] > 0]
                    if not live: break
                    nl = min(len(live), rnd.choices([1, 2, 3], weights=[72, 22, 6])[0])
                    lines = rnd.sample(live, nl)
                    ot = rand_between(post, order_end)
                    c = pick_user(ot, sid in CAMPUS)
                    if c is None: break
                    member = c["verified"] is not None and c["verified"] <= ot
                    oid += 1
                    for b in lines:
                        q = min(b["left"], rnd.choices([1, 2, 3], weights=[78, 18, 4])[0])
                        b["left"] -= q
                        price = b["mp"] if (member and b["mp"] is not None) else b["up"]
                        W["contain"].append([oid, b["id"], q, price])
                    # 狀態
                    logs = [[oid, 1, c["id"], fmt(ot), "待取餐", "", ""]]
                    pickup_end = dt(d, pe)
                    if pickup_end <= SNAPSHOT:
                        st = rnd.choices([o[0] for o in OUTCOMES], weights=[o[1] for o in OUTCOMES])[0]
                    else:
                        st = "消費者取消" if rnd.random() < 0.1 else "待取餐"
                    if st == "已完成":
                        t = rand_between(dt(d, ps), pickup_end)
                        logs.append([oid, 2, staff_at(sid, t), fmt(t), st, "", fmt(t)])
                    elif st == "消費者取消":
                        t = rand_between(ot, order_end)
                        logs.append([oid, 2, c["id"], fmt(t), st, rnd.choice(CANCEL_USER), ""])
                    elif st == "商家取消":
                        t = rand_between(ot, dt(d, ps))
                        logs.append([oid, 2, staff_at(sid, t), fmt(t), st, rnd.choice(CANCEL_STORE), ""])
                    elif st == "逾時未取":
                        logs.append([oid, 2, "", fmt(pickup_end + timedelta(minutes=1)), st, "", ""])
                    W["orders"].append([oid, c["id"], sid, fmt(ot), new_code(), st])
                    W["status_log"].extend(logs)
                    c["last"] = max(c.get("last", ot), ot)
                    stat[st] += 1

    # 停用帳號：挑 60 位半年以上沒下單的消費者
    cut = datetime(2026, 5, 1)
    idle = [c for c in consumers[3:] if c.get("last") and c["last"] < cut]
    for c in rnd.sample(idle, min(60, len(idle))):
        W["users"][c["id"] - 1][4] = "停用"

    # ---------- 輸出 ----------
    for t, rows in W.items():
        with open(os.path.join(out, f"{t}.csv"), "w", newline="", encoding="utf-8") as fp:
            csv.writer(fp).writerows([[fmt(x) if not isinstance(x, str) else x for x in r] for r in rows])
    print("筆數：")
    for t, rows in W.items():
        print(f"  {t:14s} {len(rows):>8,}")
    print("訂單狀態：", dict(stat))

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "店家與品項價格整理表_v2.xlsx",
         sys.argv[2] if len(sys.argv) > 2 else "data")
