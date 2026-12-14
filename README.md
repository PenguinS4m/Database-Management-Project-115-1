# 臺大校園剩食預購平台（資料庫管理 115-1 第 13 組）

# 專案簡介

每天營業結束前，許多餐飲店家仍有尚未售出的餐點，造成食物浪費；另一方面，學生與教職員也不容易即時得知附近店家的剩餘餐點及供應資訊。為了解決這些問題，我們建立了「校園周邊剩食預購與取餐平台」，讓合作商家能刊登當日剩餘餐點，消費者則可依照店家、餐點分類、價格及取餐時段搜尋並預訂餐點。
消費者完成預訂後，可於指定時間到店付款及取餐；商家人員則能透過平台管理餐點、供應數量及訂單。此外，平台營運人員負責管理合作店家、使用者權限及異常訂單。透過此平台，希望減少食物浪費，同時提供消費者更便利且實惠的購餐選擇。

臺大校內與周邊店家把當天賣不完的餐點刊登成「供應批次」，消費者在網站上預訂、到店取餐付款，
平台營運人員管理店家、帳號與異常訂單。驗證過的臺大師生可享店家自訂的優惠價。

- **前端**：原生 HTML／CSS／JavaScript 單頁網站，依登入身分（消費者、商家人員、平台營運人員）顯示不同功能
- **後端**：Python + FastAPI，前後端用 REST API 溝通；SQL 直接寫在程式裡（沒有 ORM），下單用交易與列鎖防止超賣
- **PostgreSQL**：交易資料（12 張表；大量資料有 19 萬筆訂單）
- **MongoDB**：使用者行為紀錄（搜尋、瀏覽；大量資料有 91 萬筆）

團隊可先看[專案架構與 Docker 啟動流程圖](docs/專案架構與啟動流程.png)，需要調整簡報文字時可編輯 [SVG 原圖](docs/專案架構與啟動流程.svg)。

## 資料夾

```
├── docker-compose.yml   用 Docker 一次啟動全部服務
├── .env.example         設定範本（Docker 可以不用；不用 Docker 時複製成 .env）
├── frontend/            前端網站（index.html、app.js）          → 操作手冊見 frontend/README.md
├── backend/             後端 API（app/）與自動測試（tests/）     → API、業務規則見 backend/README.md
├── database/            建表 SQL、少量測試資料、大量資料備份、資料生成程式 → 見 database/README.md
├── queries/             報告用的 SQL／NoSQL 功能（見下方「報告用查詢」）
├── docker/              Docker 第一次啟動時匯入資料的腳本
└── docs/                計畫書（group13_proposal_revised.pdf）
```

## 安裝與啟動（方法一：Docker，建議）

只需要安裝 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（Windows、macOS）或 Docker Engine + Compose（Linux），不用另外裝 Python、PostgreSQL、MongoDB。

```bash
git clone https://github.com/PenguinS4m/Database-Management-Project-115-1.git
cd Database-Management-Project-115-1
docker compose up --build
```

第一次會下載映像檔並匯入少量測試資料（約 1～3 分鐘，視網路而定）。看到 `frontend-a`、`frontend-b` 啟動後就可以使用：

| 服務 | 網址 | 說明 |
|---|---|---|
| 前端 A | <http://localhost:5173> | 網站 |
| 前端 B | <http://localhost:5174> | 同一份網站再開一個，展示兩個前端同時連同一個後端 |
| 後端 API | <http://localhost:8000/docs> | 所有 API，可以直接試 |
| PostgreSQL | `localhost:5433`，帳號／密碼 `postgres`／`postgres`，資料庫 `ntu_food` | 用 pgAdmin 查看資料 |
| MongoDB | `mongodb://localhost:27018`，資料庫 `ntu_food` | 用 Compass 查看行為紀錄 |

常用指令（都在專案最上層執行）：

| 指令 | 作用 |
|---|---|
| `docker compose up --build` | 啟動（加 `-d` 改在背景執行，`docker compose logs -f` 看紀錄） |
| Ctrl+C 或 `docker compose down` | 停止，資料會保留 |
| `docker compose down -v` | 停止並**刪除資料**；下次啟動重新匯入，資料的日期也重新移到當天 |

**改用大量資料**（demo、錄影、分析查詢用）：先 `docker compose down -v`，再

```bash
DATASET=big docker compose up --build                     # macOS／Linux
$env:DATASET="big"; docker compose up --build             # Windows PowerShell
```

或在專案最上層建立 `.env`、寫一行 `DATASET=big`（其他可調整的設定見 `.env.example`）。
大量資料會在第一次啟動時把資料的「今天」移到當天，資料的「現在」是下午 5 點：
晚上還有 70 個批次可以訂、177 筆訂單待取餐，越晚啟動，越多待取餐訂單會被改成逾時未取。
要讓資料回到「今天」（例如 demo 當天），就 `docker compose down -v` 後重新啟動。

## 安裝與啟動（方法二：不用 Docker）

需要：Python 3.10 以上、PostgreSQL 16 以上、MongoDB（沒開也能跑，只是不會記錄行為）。

1. 準備資料：在 PostgreSQL 建資料庫 `ntu_food`，依序執行 `database/schema.sql`、`database/seed_small.sql`。
   要用大量資料，照 [database/README.md](database/README.md) 的「還原大量資料」做（還原 → 日期平移 → 再啟動後端）
2. 設定：把 `.env.example` 複製成 `.env`（放在專案最上層），把 `DATABASE_URL` 改成自己的 PostgreSQL 密碼
3. 啟動後端（第一個終端機）：
   ```bash
   python -m venv .venv
   # Windows: .venv\Scripts\activate    macOS／Linux: source .venv/bin/activate
   pip install -r backend/requirements.txt
   cd backend
   uvicorn app.main:app --reload
   ```
   打開 <http://localhost:8000/health> 看到 `{"status":"ok"}` 就表示連上資料庫
4. 啟動前端（第二個終端機，在專案最上層）：
   ```bash
   cd frontend
   python -m http.server 5173
   ```
   打開 <http://localhost:5173>。要第二個前端，再開一個終端機用 5174 執行同一個指令

## 測試帳號

密碼都是 `test1234`，帳號後面都是 `@test.com`。

| 少量測試資料（預設） | 身分 |
|---|---|
| `ops` | 平台營運人員 |
| `owner` | 商家人員，管理 1 號店 |
| `staff` | 商家人員，管理 2 號店 |
| `ming`、`yu` | 消費者（驗證過的臺大學生，享臺大優惠價） |
| `hua` | 消費者（一般，付原價） |

大量資料的帳號不同：`ops1`（平台營運）、`s01a`～`s21a`（各店店長，數字＝店家編號）、`ming`、`yu`、`hua` 等，完整列表見 [database/README.md](database/README.md)。

## 簡短教學：兩個前端同時操作

用少量測試資料（Docker 預設），開兩個瀏覽器視窗：

1. **前端 A**（<http://localhost:5173>）選「商家人員」、用 `owner@test.com` 登入 →「商家管理」選 1 號店 →「供應批次」刊登一批：
   供應日期選今天、總量 **1** 份、原價 60、臺大價 50，預訂截止和取餐時段設在稍後的時間
2. **前端 B**（<http://localhost:5174>）選「消費者」、用 `ming@test.com` 登入 →「找餐點」找到剛才的餐點 → 加入預訂 → 確認預訂。
   成交價是 50 元（臺大優惠），畫面上會顯示取餐碼
3. 前端 A 登出，改用 `hua@test.com` 以消費者登入，訂同一份 → 顯示「只剩 0 份」：最後一份已被前端 B 訂走，不會超賣
4. 到了取餐時段，前端 A 用 `owner@test.com` 登入 →「訂單」→「取餐核銷」輸入取餐碼，訂單變成「已完成」；
   前端 B 的「我的訂單」按「更新訂單狀態」就會看到同步後的狀態

**展示同時搶購**：在 `.env` 寫 `DEMO_LOCK_DELAY=3`，執行 `docker compose up -d backend` 讓後端套用設定。
之後兩個前端同時訂最後一份，一個成功，另一個要等前一個交易結束（約 3 秒）才收到「只剩 0 份」。展示完改回 0。

各角色的完整操作見 [frontend/README.md](frontend/README.md)；所有 API 和業務規則見 [backend/README.md](backend/README.md)。

## 測試

| 測試 | Docker | 不用 Docker（在 `backend/` 執行） |
|---|---|---|
| 功能測試（32 項，自動建立 `ntu_food_test`，不會動到正式資料） | `docker compose exec backend python -m pytest -v` | `python -m pytest -v` |
| 搶購測試：30 個請求搶 5 份，應該剛好賣 5 份（要用少量測試資料） | `docker compose exec backend python -m tests.rush_test` | `python -m tests.rush_test` |

搶購測試加 `--mode nolock`、`--mode one-sql`、`--mode repeatable-read` 是三種錯誤寫法的對照組，會超賣。詳見 [backend/README.md](backend/README.md#測試)。

## 報告用查詢（queries/）

分析（7–12）要用大量資料才看得出結果。

| 檔案 | 內容 | Docker | 不用 Docker |
|---|---|---|---|
| `sql_functions.sql` | 1–6 常用功能（和後端 SQL 相同，包在 `BEGIN … ROLLBACK` 裡，不會改到資料）<br>7–10 資料分析；附錄 A、B 商家營運摘要、平台概況 | `docker compose exec postgres psql -U postgres -d ntu_food -f /queries/sql_functions.sql` | pgAdmin 的 Query Tool |
| `nosql_functions.js` | 11 熱門搜尋關鍵字、搜了沒結果的比例<br>12 各品項近 7 天有幾個人看過 | `docker compose exec mongo mongosh ntu_food /queries/nosql_functions.js` | `mongosh ntu_food queries/nosql_functions.js` |
| `conversion_rate.py` | 12 的完整版：瀏覽（MongoDB）＋下單（PostgreSQL）算轉換率 | `docker compose exec -w /srv backend python -m queries.conversion_rate` | 在專案最上層 `python -m queries.conversion_rate` |

## 分工

| 組員 | 負責 | 主要檔案 |
|---|---|---|
| 組員一 | 關聯式資料庫設計、NoSQL 設計、資料生成與備份 | `database/` |
| 組員二 | 後端 API、交易管理、併行控制、SQL／NoSQL 功能 | `backend/`、`queries/` |
| 組員三 | 前端、角色權限操作、索引與查詢效能優化、雙前端展示 | `frontend/` |
| 組員四 | 專案管理、系統測試、README SQL 指令效能優化與索引建立分析、展示影片 | `Index_SQL analysis/` |

## 常見問題

- **`port is already allocated`**：連接埠被占用。後端 8000、前端 5173／5174 要先關掉佔用的程式（例如自己開的 uvicorn）；
  資料庫的 5433、27018 可以在 `.env` 用 `POSTGRES_PORT`、`MONGO_PORT` 改成別的
- **資料庫一直沒有變成 healthy、或匯入一半失敗**：`docker compose logs postgres mongo` 看 `[init]` 開頭的訊息，
  修正後 `docker compose down -v` 再重新啟動（資料只有在 volume 是空的時候才會匯入）
- **改了 `DATASET` 沒有效果**：要先 `docker compose down -v`
- **Windows 出現 `$'\r': command not found`**：`docker/*.sh` 被轉成了 CRLF 換行。重新 `git clone`（本專案的 `.gitattributes` 會保持 LF），或用編輯器把這兩個檔案改成 LF
- **登入失敗**：少量資料和大量資料的測試帳號不同（見「測試帳號」）
- **大量資料裡今天沒有可以訂的餐點、待取餐訂單都變成逾時未取**：資料的日期是第一次啟動時決定的，`docker compose down -v` 後重新啟動
- **不用 Docker 時一直連不上資料庫**：PostgreSQL 有沒有開、`.env` 的 `DATABASE_URL`（密碼、資料庫名稱）對不對
