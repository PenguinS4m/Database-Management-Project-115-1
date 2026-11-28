# 後端（Backend）— 臺大校園剩食交易平台

Python + FastAPI。PostgreSQL 存交易資料、MongoDB 存行為紀錄，SQL 直接寫在程式裡（沒有 ORM），報告裡的 SQL 就是程式在跑的 SQL。

## 資料夾

```
Database-Management-Project-115-1/
├── app/
│   ├── main.py            啟動點：掛上所有 API、啟動逾時排程
│   ├── config.py          設定（讀 .env）
│   ├── db.py              PostgreSQL 連線池、MongoDB、寫行為紀錄
│   ├── security.py        登入 token、角色檢查、店家授權檢查
│   ├── errors.py          資料庫錯誤 → 中文訊息
│   ├── order_service.py   ★ 下單交易、防超賣、狀態變更、逾時處理
│   └── routers/
│       ├── account.py     註冊、登入、改密碼、臺大驗證
│       ├── consumer.py    瀏覽搜尋、下單、我的訂單、取消
│       ├── merchant.py    品項、批次、店家訂單、取餐核銷
│       └── admin.py       店家、分類、帳號、角色、授權
├── database/              組員一：schema.sql、seed_small.sql、test_constraints.sql
├── queries/               報告用：重要 SQL／NoSQL 功能
├── tests/                 自動測試＋搶購測試
├── .env.example           設定範本：複製成 .env 再填自己的密碼
├── requirements.txt       需要安裝的 Python 套件
├── LICENSE
└── README.md
```

## 安裝與啟動

需要：Python 3.10 以上、PostgreSQL、MongoDB（沒開 MongoDB 也能跑，只是不會記錄行為）。

```bash
git clone https://github.com/PenguinS4m/Database-Management-Project-115-1.git
cd Database-Management-Project-115-1
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env        # Windows 用 copy；再把 .env 改成自己的資料庫密碼（.env 不會上傳到 GitHub）
```

1. 在 PostgreSQL 建資料庫 `ntu_food`，依序執行 `database/schema.sql`、`database/seed_small.sql`
   （後端用 pgcrypto 驗證密碼，seed_small.sql 會建立；若只跑 schema.sql 要自己執行 `CREATE EXTENSION IF NOT EXISTS pgcrypto;`）
2. 啟動：`python -m uvicorn app.main:app --reload`（停止請按 Ctrl+C）
3. 打開 <http://localhost:8000/docs>：所有 API 都在這裡，可以直接試。
   先 `POST /auth/login` 用 `ming@test.com` / `test1234` 登入，複製回傳的 token，
   按右上角 **Authorize** 貼上，就能用需要登入的 API。

## 測試

```bash
python -m pytest -v          # 功能測試：自動建立 ntu_food_test 資料庫，不會動到正式資料
python -m tests.rush_test    # 搶購測試（要先啟動後端）：30 個請求搶 5 份 → 應該剛好賣 5 份
python -m tests.rush_test --mode nolock           # 對照組：不加鎖 → 超賣
python -m tests.rush_test --mode one-sql          # 對照組：鎖和計算寫在同一個 SQL → 超賣
python -m tests.rush_test --mode repeatable-read  # 對照組：隔離層級改 REPEATABLE READ → 超賣
```

## 給前端（組員三）

- 登入後在 header 帶 `Authorization: Bearer <token>`
- 錯誤一律回 `{"detail": "中文訊息"}`，直接顯示即可；401 = 要重新登入、403 = 沒權限、409 = 衝突（庫存不足、訂單狀態已改變）
- 登入回應的 `roles` 決定要顯示哪些選單；`managed_stores` 是商家人員可以管理的店
- 餐點列表同時有 `unit_price`（原價）與 `member_price`（臺大價，null = 沒有優惠）、`available`（剩餘份數）
- 展示搶購：`.env` 設 `DEMO_LOCK_DELAY=3` 重開後端，兩個前端同時對最後一份下單 → 一個成功、另一個等 3 秒後顯示「只剩 0 份」
