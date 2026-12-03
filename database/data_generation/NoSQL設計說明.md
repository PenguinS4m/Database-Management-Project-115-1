# NoSQL 設計說明（MongoDB）

## 為什麼用 MongoDB 存行為紀錄
- **量大、只新增不修改**：每次搜尋、每次點進品項都產生一筆，筆數是訂單的好幾倍（目前約 90 萬筆），放在 MongoDB 不會拖慢 PostgreSQL 的交易。
- **欄位不固定**：搜尋的篩選條件每次不同（有時篩分類、有時篩價格），用文件（document）的巢狀欄位 `filters` 最自然；關聯式資料表要嘛開很多可空欄位、要嘛再拆表。
- **分析用聚合管線（aggregation pipeline）**：分組、計算比例、依時段統計都能直接在資料庫完成。
- 訂單、付款等需要交易與一致性的資料仍放 PostgreSQL；兩邊用 `user_id`、`item_id`、`batch_id`、`order_id` 對應。

## 資料庫與集合
資料庫 `foodsave`，兩個集合（collection）：

### search_log（搜尋紀錄）
| 欄位 | 型態 | 說明 |
|---|---|---|
| `_id` | ObjectId | MongoDB 自動產生 |
| `user_id` | int | 對應 PostgreSQL `users.user_id` |
| `session_id` | string | 同一次使用的工作階段，用來串起搜尋與之後的瀏覽 |
| `keyword` | string | 搜尋關鍵字 |
| `filters` | object | 篩選條件，可能有 `category`、`campus_only`、`max_price`，也可能是空的 |
| `result_count` | int | 當時找到幾個開放中的批次（0 ＝ 沒有結果） |
| `searched_at` | date | 搜尋時間（UTC） |
| `device` | string | `mobile` / `desktop` |

```json
{
  "user_id": 111,
  "session_id": "S0312640",
  "keyword": "涼麵",
  "filters": { "category": "麵食" },
  "result_count": 1,
  "searched_at": { "$date": "2025-08-31T23:39:57Z" },
  "device": "mobile"
}
```

### view_log（瀏覽紀錄）
| 欄位 | 型態 | 說明 |
|---|---|---|
| `user_id` | int | 對應 `users.user_id` |
| `session_id` | string | 工作階段 |
| `batch_id`、`item_id`、`store_id` | int | 對應 `supply_batch`、`meal_item`、`store` |
| `item_name`、`store_name`、`category`、`price` | string / int | **刻意冗餘**：瀏覽當下的名稱與價格快照，分析時不必回 PostgreSQL 做 join |
| `source` | string | 從哪裡點進來：`search` / `home` / `store_page` |
| `search_keyword` | string / null | 若從搜尋點進來，搜尋的關鍵字 |
| `viewed_at` | date | 瀏覽時間（UTC） |
| `duration_sec` | int | 停留秒數 |
| `device` | string | `mobile` / `desktop` |
| `ordered` | bool | 這次瀏覽後是否下單 |
| `order_id` | int / null | 下單的話，對應 `orders.order_id` |

```json
{
  "user_id": 98, "session_id": "S0000040",
  "batch_id": 9, "item_id": 19, "item_name": "黑胡椒鐵板麵（蛋＋肉片）",
  "store_id": 2, "store_name": "肥熊早早午餐（臺大合作社第一小吃部）",
  "category": "麵食", "price": 50,
  "source": "search", "search_keyword": "鐵板麵",
  "viewed_at": { "$date": "2025-09-01T00:39:52Z" }, "duration_sec": 17, "device": "mobile",
  "ordered": true, "order_id": 40
}
```

### 驗證規則與索引
- 兩個集合都設了 `$jsonSchema` 驗證：必填欄位、型態、`source` 與 `device` 只能是規定的值、`result_count` 與 `duration_sec` 不能是負數。
- 索引：
  - `search_log`：`{keyword: 1, searched_at: -1}`、`{user_id: 1, searched_at: -1}`
  - `view_log`：`{item_id: 1, viewed_at: -1}`、`{user_id: 1, viewed_at: -1}`、`{session_id: 1}`

### 時間
MongoDB 的日期一律存 UTC（臺灣時間 −8 小時）；依小時統計時用 `{"$hour": {"date": "$viewed_at", "timezone": "+08:00"}}` 轉回臺灣時間。

## 資料怎麼產生（gen_behavior.py）
讀 PostgreSQL 的生成資料（`data/*.csv`），讓行為紀錄和訂單對得上：
- **有下單的工作階段**：每張訂單前 1～15 分鐘開始；一半先搜尋（關鍵字取自下單品項）；可能先看 0～3 個別的品項，再看下單的品項（`ordered = true`、`order_id` 對應訂單）。
- **只看不買的工作階段**：數量約為訂單的 1.1 倍；六成會先搜尋，其中約兩成搜尋平台上沒有賣的東西（牛排、珍珠奶茶、火鍋…）。
- **搜尋結果**依搜尋當下真正開放的批次計算，所以「早上搜便當」可能找不到。
- 甜點、壽司比較常被點進去看，但價格較高，所以轉單率較低。
- 平台上的品項叫「魯肉飯」，使用者常搜「滷肉飯」→ 找不到，可說明需要同義詞搜尋。

筆數：`search_log` 224,036 筆、`view_log` 688,992 筆（其中 248,110 筆有下單，等於 `contain` 的筆數）。

## 營運分析（nosql_analysis.py）

### 分析一（主要）：品項瀏覽轉單率
「很多人看、很少人買」的品項，代表價格或取餐時間可能不合適，可以建議商家調整折扣。

```js
db.view_log.aggregate([
  { $group: { _id: "$item_id", item_name: { $first: "$item_name" }, store_name: { $first: "$store_name" },
              views: { $sum: 1 }, ordered_views: { $sum: { $cond: ["$ordered", 1, 0] } },
              avg_price: { $avg: "$price" } } },
  { $match: { views: { $gte: 1000 } } },
  { $project: { item_name: 1, store_name: 1, views: 1, ordered_views: 1,
                conversion_pct: { $round: [{ $multiply: [{ $divide: ["$ordered_views", "$views"] }, 100] }, 1] } } },
  { $sort: { conversion_pct: 1 } },
  { $limit: 10 }
])
```
結果：轉單率最低的都是山摺山、Flügel 的蛋糕（約 15%），自助餐餐盒最高（約 62%）。

### 分析二：有人找、沒人賣
依關鍵字統計「搜尋結果為 0」的次數與比例：
- 零結果 100%：平台上完全沒有（牛排、珍珠奶茶、火鍋、鹽酥雞、拉麵…）→ 招商方向
- 零結果低於 100%：有賣，但使用者搜尋時沒有開放的批次（飯糰 24%、飯捲 39%、涼麵 44%）→ 建議商家調整上架時段

### 分析三：各時段瀏覽量
16 點最多人瀏覽（約 12 萬次），其次 15、17 點；上午 9～11 點是第二個高峰（早餐、午餐店）。可建議商家在下午 3 點前上架晚餐時段的剩食。

## 還原備份
```
mongorestore --archive=foodsave_mongo.archive.gz --gzip
```
或在 MongoDB Compass 匯入。重新生成：
```
pip install pymongo
python gen_behavior.py data mongodb://localhost:27017 foodsave
python nosql_analysis.py mongodb://localhost:27017 foodsave
```

## 給後端（組員二）
- 使用者每次搜尋：`insert_one` 一筆 `search_log`。
- 使用者點進品項：`insert_one` 一筆 `view_log`（`ordered` 先填 `false`）。
- 下單成功後：把同一個 `session_id` 中這次下單批次的瀏覽紀錄更新為 `ordered: true`、`order_id`。
- 寫 MongoDB 失敗不應影響下單（行為紀錄不是交易的一部分）。
