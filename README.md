# 後端（Backend）— 臺大校園剩食交易平台

Python + FastAPI。PostgreSQL 存交易資料、MongoDB 存行為紀錄，SQL 直接寫在程式裡（沒有 ORM），報告裡的 SQL 就是程式在跑的 SQL。

## 資料夾

```
Database-Management-Project-115-1/
├── app/
│   ├── main.py            啟動點：掛上所有 API、啟動逾時排程
│   ├── config.py          設定（讀 .env）
│   ├── db.py              PostgreSQL 連線池、MongoDB 行為紀錄（search_log、view_log）
│   ├── security.py        登入 token、角色檢查、店家授權檢查
│   ├── errors.py          資料庫錯誤 → 中文訊息
│   ├── order_service.py   ★ 下單交易、防超賣、狀態變更、逾時處理
│   └── routers/
│       ├── account.py     註冊、登入、改密碼、臺大驗證
│       ├── consumer.py    瀏覽搜尋、下單、我的訂單、取消
│       ├── merchant.py    店家資料、品項、批次、店家訂單、取餐核銷、營運摘要
│       └── admin.py       店家、分類、帳號、角色、授權、處理異常（批次、訂單）、平台概況
├── database/              組員一：建表、少量測試資料、大量資料備份、日期平移（說明見 database/README.md）
├── queries/               報告用的 SQL／NoSQL 功能（見下方「報告用查詢」）
├── tests/                 test_api.py 自動測試、rush_test.py 搶購測試
├── .env.example           設定範本：複製成 .env 再填自己的密碼
├── requirements.txt       需要安裝的 Python 套件
├── LICENSE
└── README.md
```

## 安裝

需要：Python 3.10 以上、PostgreSQL、MongoDB（沒開 MongoDB 也能跑，只是不會記錄行為）。
要用大量資料的話，PostgreSQL 要 16 以上，還要裝 MongoDB Database Tools（`mongorestore`）。

```bash
git clone https://github.com/PenguinS4m/Database-Management-Project-115-1.git
cd Database-Management-Project-115-1
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env        # Windows 用 copy；再把 .env 改成自己的資料庫密碼（.env 不會上傳到 GitHub）
```

## 準備資料（二選一）

| | 少量測試資料 | 大量資料 |
|---|---|---|
| 用途 | 開發、試 API、搶購測試 | demo、錄影、報告的分析查詢 |
| PostgreSQL | 每張表幾筆 | 訂單 192,987 筆、批次 47,498 個 |
| MongoDB | 空的，用了 API 才會有紀錄 | 行為紀錄 913,028 筆 |
| 測試帳號 | `ops`、`owner`、`staff`、`ming`、`hua`、`yu` | `ops1`、`s01a`（1 號店店長）、`ming`、`hua`、`yu` 等，完整列表見 `database/README.md` |

帳號後面都是 `@test.com`，密碼都是 `test1234`；`ming@test.com`（臺大學生）兩種資料都有。

**少量測試資料**：在 PostgreSQL 建資料庫 `ntu_food`，依序執行 `database/schema.sql`、`database/seed_small.sql`
（後端用 pgcrypto 驗證密碼，seed_small.sql 會建立；若只跑 schema.sql 要自己執行 `CREATE EXTENSION IF NOT EXISTS pgcrypto;`）

**大量資料**：照 `database/README.md` 的「還原大量資料」做，共三步：
1. PostgreSQL：還原 `database/backup/foodsave.backup` 到 `ntu_food`，再建立 pgcrypto
2. MongoDB：用 `mongorestore` 還原到 `ntu_food`（要和 `.env` 的 `MONGO_DB` 一樣）
3. 日期平移：執行 `database/shift_dates.sql` 和 `database/shift_dates.js`，把資料的「今天」移到執行當天

注意：
- **順序一定是「還原 → 平移 → 啟動後端」**。後端一啟動就會把取餐時間已過的訂單改成逾時未取；
  後端寫入的瀏覽紀錄是現在的時間，之後再跑 `shift_dates.js` 會以為已經平移過
- 資料的「現在」是當天下午 5 點：晚上還有 70 個批次可以訂、177 筆訂單待取餐，取餐時段最晚到 21:30。
  越晚啟動後端，越多待取餐訂單會被改成逾時未取，所以要 demo 當天的訂單請在傍晚啟動
- 用過後端之後要讓資料回到「今天」（例如 demo 當天）：重新還原再平移，不要直接再跑一次平移

## 啟動

1. 在專案資料夾執行 `python -m uvicorn app.main:app --reload`（停止請按 Ctrl+C）
2. 打開 <http://localhost:8000/docs>：所有 API 都在這裡，可以直接試。
   先 `POST /auth/login` 用 `ming@test.com` / `test1234` 登入，複製回傳的 token，
   按右上角 **Authorize** 貼上，就能用需要登入的 API。
3. `GET /health` 回 `{"status": "ok"}` 表示 PostgreSQL 連線正常（不會檢查 MongoDB）

## API 一覽（計畫書 1.4）

參數與回應格式以 <http://localhost:8000/docs> 為準。商家人員的 API 在 `/merchant`、營運人員的在 `/admin`，
都只能操作自己有權限的資料（沒權限回 403）。

**共通**：`POST /auth/register` 註冊（自動成為消費者）、`POST /auth/login` 登入、`GET /me`、`PUT /me/password`、
`POST /me/ntu/send-code` → `POST /me/ntu/verify` 臺大身分驗證

**消費者**

| API | 功能 |
|---|---|
| `GET /batches` | 搜尋目前可訂的剩食。篩選：`keyword`（品名、店名）、`store_id`、`category_id`、`supply_date`、`min_price`／`max_price`（比的是 `my_price`）、`pickup_from`／`pickup_to`（取餐時段和這段時間有重疊就列出） |
| `GET /batches/{id}` | 餐點詳細：內容、取餐地址、剩餘份數 |
| `GET /categories`、`GET /stores` | 篩選用的分類、營運中的店家 |
| `POST /orders` | 下單 |
| `GET /orders/mine` | 我的訂單：`status`、`date_from`／`date_to`（取餐日期）、`limit`／`offset`（分頁） |
| `GET /orders/{id}` | 訂單詳細與狀態歷史（取餐碼只有本人看得到） |
| `POST /orders/{id}/cancel` | 取消（要填原因） |

**商家人員**

| API | 功能 |
|---|---|
| `GET /merchant/stores`、`PUT /merchant/stores/{id}` | 我管理的店家；更新店名、聯絡方式、取餐地址（停用店家要找平台） |
| `GET`／`POST /merchant/stores/{id}/items`、`PUT /merchant/items/{id}` | 品項：新增、修改、上架／下架 |
| `GET /merchant/stores/{id}/batches` | 批次：`supply_date`（不填 = 今天以後）、`pickup_start`；`reserved`（待取餐份數）就是應備餐數量 |
| `POST /merchant/stores/{id}/batches`、`PUT /merchant/batches/{id}` | 刊登批次；調整供應量、價格、開放／停止 |
| `GET /merchant/stores/{id}/orders` | 訂單：`supply_date`（不填 = 今天）、`pickup_start`、`status`、`limit`／`offset` |
| `POST /merchant/stores/{id}/pickup` | 輸入取餐碼完成取餐 |
| `POST /merchant/orders/{id}/cancel` | 商家取消（要填原因，取餐結束前） |
| `GET /merchant/stores/{id}/summary` | 營運摘要：`date_from`／`date_to`（不填 = 近 7 天），各品項的供應、完成、待取、取消、逾時份數與營收（只算已完成） |

**平台營運人員**

| API | 功能 |
|---|---|
| `GET`／`POST /admin/stores`、`PUT /admin/stores/{id}` | 店家：新增時要帶 `manager_user_id`（第一位商家人員）；停用 = 把 `status` 改成停用 |
| `GET`／`POST /admin/stores/{id}/managers`、`POST /admin/stores/{id}/managers/{user_id}/revoke` | 店家授權與授權歷史 |
| `GET /admin/users`、`PUT /admin/users/{id}/status`、`GET`／`POST /admin/users/{id}/roles`、`POST /admin/users/{id}/roles/revoke` | 帳號啟用／停用、角色與角色歷史 |
| `POST /admin/categories`、`PUT /admin/categories/{id}` | 分類 |
| `GET /admin/batches`、`PUT /admin/batches/{id}/status` | 查批次（不填日期 = 今天，可依店家、狀態）；停止或重新開放異常批次的新預訂 |
| `GET /admin/orders`、`POST /admin/orders/{id}/cancel` | 查訂單歷史（店家、消費者、狀態、取餐日期、`limit`／`offset`；沒指定消費者也沒指定日期時只列今天的）；代商家取消（取餐結束前） |
| `GET /admin/overview` | 平台概況：`date_from`／`date_to`（不填 = 近 7 天）、`store_id`，依日期與店家列出供應量、完成取餐量、取消與逾時的訂單數 |

## 業務規則（計畫書 1.3）

違反規則時回 400（同時操作造成的衝突回 409），`detail` 是中文原因。

| 規則 | 計畫書 |
|---|---|
| 下單：每個批次都要開放、品項上架、店家營運中、還沒過預訂截止、份數足夠；有一項不符合，整張訂單都不成立。多人同時搶也不會超賣 | 1.3.4(2) |
| 一張訂單只能有同一家店、同一個取餐時段（日期與起訖時間都相同）的批次 | 1.3.4(1) |
| 剩餘份數 = 供應量 − 待取餐 − 已完成。取消、逾時的份數會釋出，但仍要在預訂截止前才能再被訂 | 1.3.4(3) |
| 供應量可以改，但不能少於已預訂加已取走的份數 | 1.3.4(3) |
| 批次有訂單之後，原價、優惠價都不能改；品項、預訂截止、取餐時段本來就不開放修改。要不同條件請另外刊登一批 | 1.3.4(4) |
| 消費者在取餐開始前可以取消；開始後要請店家處理 | 1.3.5(1) |
| 只有在取餐時段內（開始 ≤ 現在 < 結束）才能完成取餐，每張訂單只能完成一次 | 1.3.3、1.3.5(2) |
| 到了取餐結束時間還沒完成 → 系統改成逾時未取（預設每 60 秒檢查一次）。取餐結束後商家、平台也不能再取消，沒來拿的一律記逾時未取 | 1.3.5(3) |
| 訂單只能從待取餐變成其他狀態，變過就不能再改；兩個人同時處理同一張，後到的回 409 | 1.3.5(3)、1.3.6 |
| 平台代商家取消記為「商家取消」，狀態歷史的操作者記這位營運人員 | 1.3.6 |
| 每家店至少一位商家人員：新增店家要同時指定；撤銷授權或撤銷商家人員角色會讓店家沒人管時擋下（停用的店也一樣）。撤銷角色和授權同時發生時會排隊，不會漏擋 | 1.3.1 |
| 店家停用後，被授權的商家人員仍可處理未結訂單 | 1.3.6 |
| 品項名稱、說明可以修正，但已有交易的品項不能改分類 | 1.3.6 |
| 品項的名稱、內容說明、保存或食用提醒都必填；店家的名稱、聯絡方式、地址必填；取消一定要有原因。只有空白也算沒填 | 1.3.2、1.3.5(1) |
| 停用、下架、撤銷都只改狀態或填撤銷時間，不刪資料 | 1.3.1、1.3.6 |
| 成交價：下單當下已驗證的臺大師生、而且批次有優惠價 → 優惠價，其他付原價；搜尋結果的 `my_price` 用同一個規則 | 計畫書沒有（組員一 schema 新增的臺大優惠） |

## 測試

```bash
python -m pytest -v          # 功能測試：自動建立 ntu_food_test 資料庫，不會動到正式資料
python -m tests.rush_test    # 搶購測試（要先啟動後端）：30 個請求搶 5 份 → 應該剛好賣 5 份
python -m tests.rush_test --mode nolock           # 對照組：不加鎖 → 超賣
python -m tests.rush_test --mode one-sql          # 對照組：鎖和計算寫在同一個 SQL → 超賣
python -m tests.rush_test --mode repeatable-read  # 對照組：隔離層級改 REPEATABLE READ → 超賣
```

- 功能測試每次都用 `schema.sql`、`seed_small.sql` 重建 `ntu_food_test`（PostgreSQL 帳號要能建立資料庫，`postgres` 可以）；
  MongoDB 用 mongomock 模擬，不用開
- 搶購測試用的是 `ntu_food` 和少量測試資料的帳號（`owner`、`ming`…），**資料庫是大量資料時會登入失敗**。
  它會在 1 號店新增一個明天的批次，測完把測試訂單改成商家取消、批次改成停止

## 報告用查詢（queries/）

| 檔案 | 內容 | 執行方式 |
|---|---|---|
| `sql_functions.sql` | 1–6：使用者最常用的功能，和後端程式裡的 SQL 相同（範例值來自少量測試資料，包在 `BEGIN … ROLLBACK` 裡，不會改到資料）<br>7–10：資料分析<br>附錄 A、B：商家營運摘要、平台概況（和後端相同） | pgAdmin 開 `ntu_food` 的 Query Tool 執行 |
| `nosql_functions.js` | 11：近 7 天熱門搜尋關鍵字、搜了沒結果的比例<br>12：各品項近 7 天有幾個人看過 | `mongosh ntu_food queries/nosql_functions.js`，或貼到 Compass 的 mongosh（會順便建立兩個時間索引） |
| `conversion_rate.py` | 12 的完整版：瀏覽人數（MongoDB）和下單人數（PostgreSQL）合併算轉換率 | `python -m queries.conversion_rate` |

分析（7–12）要用大量資料才看得出結果；「近 7 天」「近 30 天」是從今天往回算，所以日期要先平移。

## 行為紀錄（MongoDB）

格式和組員一的大量資料相同：`search_log`、`view_log` 兩個集合，欄位與驗證規則見 `database/data_generation/NoSQL設計說明.md`。
所以報告的 NoSQL 查詢（`queries/nosql_functions.js`、`queries/conversion_rate.py`）可以同時查到大量資料和後端新產生的紀錄。

| 時機 | 寫入 |
|---|---|
| `GET /batches` 有輸入關鍵字 | `search_log` 一筆（只篩分類、店家、日期不算搜尋，不記） |
| `GET /batches/{id}` 點進品項 | `view_log` 一筆，`ordered: false` |
| `POST /orders` 下單成功 | 同一個工作階段裡，每個下單批次最近一筆瀏覽改成 `ordered: true`、`order_id` |

- `session_id`：同一個人連續使用算同一段，閒置超過 30 分鐘就開新的一段；後端產生的以 `W` 開頭（生成資料是 `S`＋7 位數字，不會撞號）
- `source`：點進的品項在同一段最近一次的列表裡 → 列表有關鍵字是 `search`、只看某家店是 `store_page`；其他都是 `home`。`search_keyword` 只有 `search` 才有值
- `device`：由瀏覽器的 User-Agent 判斷手機或電腦
- `duration_sec`（停留秒數）後端無法得知，所以不寫（驗證規則允許沒有這個欄位，但不允許 null）
- 都在 API 回應送出之後才寫；MongoDB 沒開或寫入失敗，只會在終端機印「[行為紀錄略過]」，不影響搜尋與下單

## 給前端（組員三）

- 登入後在 header 帶 `Authorization: Bearer <token>`
- 錯誤一律回 `{"detail": "中文訊息"}`，直接顯示即可；401 = 要重新登入、403 = 沒權限、409 = 衝突（庫存不足、訂單狀態已改變）
- 登入回應的 `roles` 決定要顯示哪些選單；`managed_stores` 是商家人員可以管理的店
- 餐點列表同時有 `unit_price`（原價）、`member_price`（臺大價，null = 沒有優惠）、`my_price`（這個人實際要付的價格）、`available`（剩餘份數）
- `GET /batches` 的 `keyword` 比對品名和店名；要依分類篩選請用 `category_id`；價格篩選比的是 `my_price`
- 三個訂單列表（`/orders/mine`、`/merchant/stores/{id}/orders`、`/admin/orders`）依下單時間新到舊，一次最多 `limit` 筆（預設 200、最多 500）；
  拿到的筆數等於 `limit` 時可能還有，`offset` 加上 `limit` 再查一次就是下一頁
- 依計畫書調整、前端要跟著改的地方：
  - `POST /admin/stores` 一定要帶 `manager_user_id`（沒帶回 422；那個人不是商家人員回 400，店家也不會建立）
  - 消費者取消的期限改成「取餐開始前」（原本是預訂截止前）；商家、平台取消要在取餐結束前
  - 取餐碼只能在取餐時段內核銷，太早或太晚都回 400
  - 批次有訂單之後改價格、品項有交易之後改分類都回 400
  - 品項的 `description`、`reminder` 不能是空字串（回 422）
- 展示搶購：`.env` 設 `DEMO_LOCK_DELAY=3` 重開後端，兩個前端同時對最後一份下單 → 一個成功、另一個等 3 秒後顯示「只剩 0 份」
- 行為紀錄由後端自動寫入（見上一節），前端不用另外呼叫 API；餐點詳細頁請用 `GET /batches/{id}` 取得，瀏覽才會被記錄

## 常見問題

- **啟動時一直連不上資料庫**：PostgreSQL 有沒有開、`.env` 的 `DATABASE_URL`（密碼、資料庫名稱）對不對
- **終端機出現「[行為紀錄略過]」**：MongoDB 沒開或連不上；搜尋、下單照常，只是這筆行為沒記到
- **登入失敗**：兩種資料的測試帳號不同（見「準備資料」）
- **大量資料裡今天沒有可以訂的餐點、待取餐訂單都變成逾時未取**：沒有平移、平移前就啟動過後端，或啟動得太晚 → 重新還原、平移
