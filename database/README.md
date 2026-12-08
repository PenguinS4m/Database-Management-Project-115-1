# 資料庫

PostgreSQL 存交易資料、MongoDB 存使用者行為紀錄。這個資料夾有建表 SQL、大量資料的備份、資料生成程式和說明。

## 檔案

```
database/
├── schema.sql                    建表：12 張表、2 個 view、5 個 trigger（可重複執行）
├── seed_small.sql                少量測試資料（開發、自動測試用）
├── test_constraints.sql          33 個規則測試（只適用 seed_small）
├── shift_dates.sql               日期平移（PostgreSQL）：把資料的「今天」移到執行當天
├── shift_dates.js                日期平移（MongoDB）
├── 店家與品項價格整理表_v2.xlsx   21 家店、159 個品項的真實價格與來源
├── backup/
│   ├── foodsave.backup           PostgreSQL 大量資料備份（pg_dump -Fc）
│   └── foodsave_mongo.archive.gz MongoDB 行為紀錄備份（mongodump --gzip）
└── data_generation/
    ├── gen_data.py               PostgreSQL 資料生成（讀 xlsx → CSV）
    ├── load_data.sql             把 CSV 匯入 PostgreSQL
    ├── verify_data.sql           還原後的檢查（筆數、每月訂單、角色、優惠價、5 個規則測試）
    ├── gen_behavior.py           MongoDB 行為紀錄生成
    ├── nosql_analysis.py         MongoDB 三個分析
    ├── analysis_output.txt       分析結果
    ├── 資料生成說明.md            生成規則
    └── NoSQL設計說明.md           MongoDB 集合、欄位、驗證規則、索引、後端寫入方式
```

## 兩種資料

| | 少量測試資料 | 大量資料（展示、效能分析用） |
|---|---|---|
| 建立方式 | 執行 `schema.sql`、`seed_small.sql` | 還原 `backup/` 的兩個備份 |
| 筆數 | 每張表幾筆 | 訂單 192,987 筆、行為紀錄 913,028 筆 |
| 用途 | 開發、自動測試、`test_constraints.sql` | demo、錄影、索引效能比較、NoSQL 分析 |

## 還原大量資料

用 Docker 啟動的話不用手動做：`DATASET=big docker compose up --build` 會自動完成下面三步（見[專案最上層 README](../README.md)）。

需要：PostgreSQL 16 以上；MongoDB Community Server 與 MongoDB Database Tools。

### 1. PostgreSQL

1. pgAdmin 新增資料庫 `ntu_food`（和後端 `.env` 一致；已經有的話先刪掉重建）
2. 對 `ntu_food` 按右鍵 → Restore → Format 選 Custom or tar → 選 `backup/foodsave.backup` → Restore
3. 開 `ntu_food` 的 Query Tool 執行（後端登入用 pgcrypto 驗證密碼，備份裡沒有）：
   ```sql
   CREATE EXTENSION IF NOT EXISTS pgcrypto;
   ```

指令版：
```
createdb -U postgres ntu_food
pg_restore -U postgres -d ntu_food backup/foodsave.backup
psql -U postgres -d ntu_food -c "CREATE EXTENSION IF NOT EXISTS pgcrypto;"
```

想確認資料正確：在 Query Tool 執行 `data_generation/verify_data.sql`（不會修改資料）。

### 2. MongoDB

在 `database/backup` 開終端機（備份裡的資料庫名稱是 `foodsave`，用 `--nsFrom/--nsTo` 還原成 `ntu_food`）：
```
mongorestore --archive=foodsave_mongo.archive.gz --gzip --nsFrom="foodsave.*" --nsTo="ntu_food.*"
```
- 出現「無法辨識 mongorestore」：Database Tools 沒加進 PATH，改用
  `& "C:\Program Files\MongoDB\Tools\100\bin\mongorestore.exe" --archive=foodsave_mongo.archive.gz --gzip --nsFrom="foodsave.*" --nsTo="ntu_food.*"`
- 重新還原：指令最後加 `--drop`
- 用 Compass 連 `mongodb://localhost:27017`，`ntu_food` 裡應該有 `search_log` 224,036 筆、`view_log` 688,992 筆

### 3. 日期平移（啟動後端之前）

原始資料的「今天」是 2026/11/30（當晚 70 個批次開放、177 筆待取餐）。後端的逾時排程和「近 7 天」查詢都看真實時間，所以每次還原後要先把資料移到今天：

1. pgAdmin 開 `ntu_food` 的 Query Tool，執行 `shift_dates.sql`
2. Compass 左下角打開 `>_MONGOSH`，輸入 `use ntu_food`，再把 `shift_dates.js` 整份貼上執行（有裝 mongosh 的話：`mongosh ntu_food shift_dates.js`）
3. 再啟動後端

注意：
- **一定要在啟動後端之前平移**，否則待取餐訂單會先被判成逾時；順序弄錯就重新還原
- 兩個都要執行，PostgreSQL 和 MongoDB 的日期才會一致；重複執行沒關係（已經是今天就不會再移）
- 預設移到今天；要指定日期，改腳本裡的 `target`
- 只會整天平移，星期幾會跟著變（原始的 11/30 是星期一；校內店週末公休的規則在週末平移時看起來會不同）
- 筆數、資料之間的關係都不變，平移後 `verify_data.sql` 的規則測試一樣全部通過

## 測試帳號（密碼都是 `test1234`）

| 帳號 | 身分 |
|---|---|
| `ops1@test.com`、`ops2@test.com` | 平台營運人員 |
| `ops3@test.com` | 曾是營運人員，2026/3 起為 4 號店（銅板披薩）商家人員 |
| `s01a@test.com` ～ `s21a@test.com` | 各店店長（數字＝店家編號） |
| `s01b@test.com` ～ `s21b@test.com` | 店員 |
| `s03c`、`s06c`、`s10c`、`s13c`、`s15c`、`s19c`（@test.com） | 接任店員（前一位店員已離職） |
| `s12b@test.com` | 2026/4 從 12 號店調到 6 號店 |
| `ming@test.com`、`yu@test.com` | 臺大學生（有臺大優惠價） |
| `hua@test.com` | 一般消費者 |

（`seed_small.sql` 的帳號不同，見該檔案。）

## 資料內容

- 期間 2025/9/1～2026/11/30（平移前），依臺大行事曆概估：學期中訂單多、寒暑假約 4 成、考試週增加、春節店家休息
- 21 家真實店家（校內 5、校外 16）、159 個品項，價格來源見 xlsx
- 消費者 5,000 人，約 70% 是臺大師生；訂單結果：已完成 80%、消費者取消 10%、逾時未取 7%、商家取消 3%

| 表 | 筆數 | 表 | 筆數 |
|---|---:|---|---:|
| users | 5,052 | meal_item | 159 |
| user_role | 5,105 | supply_batch | 47,498 |
| ntu_member | 3,384 | orders | 192,987 |
| store | 21 | contain | 248,110 |
| manage | 50 | status_log | 385,797 |
| manage_period | 50 | category | 10 |

MongoDB：`search_log` 224,036 筆、`view_log` 688,992 筆（其中 248,110 筆有下單，等於 `contain` 筆數）。設計與分析見 `data_generation/NoSQL設計說明.md`。

## 重新生成資料（一般不需要）

固定亂數種子，每次結果相同。在 `database/data_generation` 執行：
```
pip install openpyxl bcrypt pymongo
python gen_data.py ../店家與品項價格整理表_v2.xlsx data
createdb -U postgres ntu_food
psql -U postgres -d ntu_food -f ../schema.sql
psql -U postgres -d ntu_food -f load_data.sql
python gen_behavior.py data mongodb://localhost:27017 ntu_food
python nosql_analysis.py mongodb://localhost:27017 ntu_food
```
要改期間、人數、訂單量，改 `gen_data.py` 最上面的參數（`gen_behavior.py` 的 `SNAPSHOT` 要跟著改）。
