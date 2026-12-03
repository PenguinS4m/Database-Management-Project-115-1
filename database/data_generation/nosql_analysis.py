"""
NoSQL 營運分析（MongoDB aggregation pipeline）
用法：python nosql_analysis.py mongodb://localhost:27017 foodsave
"""
import sys
from pymongo import MongoClient

db = MongoClient(sys.argv[1] if len(sys.argv) > 1 else "mongodb://localhost:27017")[
    sys.argv[2] if len(sys.argv) > 2 else "foodsave"]

# ---------- 分析一：品項瀏覽轉單率（很多人看、很少人買的品項） ----------
pipeline_conversion = [
    {"$group": {
        "_id": "$item_id",
        "item_name": {"$first": "$item_name"},
        "store_name": {"$first": "$store_name"},
        "category": {"$first": "$category"},
        "views": {"$sum": 1},
        "ordered_views": {"$sum": {"$cond": ["$ordered", 1, 0]}},
        "avg_price": {"$avg": "$price"},
    }},
    {"$match": {"views": {"$gte": 1000}}},
    {"$project": {
        "item_name": 1, "store_name": 1, "category": 1, "views": 1, "ordered_views": 1,
        "avg_price": {"$round": ["$avg_price", 0]},
        "conversion_pct": {"$round": [{"$multiply": [{"$divide": ["$ordered_views", "$views"]}, 100]}, 1]},
    }},
    {"$sort": {"conversion_pct": 1}},
    {"$limit": 10},
]

# ---------- 分析二：有人找、沒人賣（搜尋結果為 0 的關鍵字） ----------
# 零結果比例 100% ＝ 平台上完全沒有這類商品；低於 100% ＝ 有賣，但搜尋當時沒有開放的批次（時段不對）
pipeline_unmet = [
    {"$group": {"_id": "$keyword", "searches": {"$sum": 1},
                "zero": {"$sum": {"$cond": [{"$eq": ["$result_count", 0]}, 1, 0]}},
                "users": {"$addToSet": {"$cond": [{"$eq": ["$result_count", 0]}, "$user_id", "$$REMOVE"]}}}},
    {"$match": {"zero": {"$gt": 0}}},
    {"$project": {"searches": 1, "zero": 1, "users": {"$size": "$users"},
                  "zero_pct": {"$round": [{"$multiply": [{"$divide": ["$zero", "$searches"]}, 100]}, 1]}}},
    {"$sort": {"zero": -1}},
    {"$limit": 15},
]

# ---------- 分析三：各時段瀏覽量（臺灣時間） ----------
pipeline_hourly = [
    {"$group": {"_id": {"$hour": {"date": "$viewed_at", "timezone": "+08:00"}}, "views": {"$sum": 1},
                "orders": {"$sum": {"$cond": ["$ordered", 1, 0]}}}},
    {"$sort": {"_id": 1}},
]

# ---------- 分類轉單率 ----------
pipeline_category = [
    {"$group": {"_id": "$category", "views": {"$sum": 1}, "ordered": {"$sum": {"$cond": ["$ordered", 1, 0]}}}},
    {"$project": {"views": 1, "ordered": 1,
                  "conversion_pct": {"$round": [{"$multiply": [{"$divide": ["$ordered", "$views"]}, 100]}, 1]}}},
    {"$sort": {"conversion_pct": 1}},
]

if __name__ == "__main__":
    print("【分析一】瀏覽轉單率最低的 10 個品項（瀏覽 ≥ 1000 次）")
    for r in db.view_log.aggregate(pipeline_conversion):
        print(f"  {r['item_name']}（{r['store_name']}）瀏覽 {r['views']:,}、下單 {r['ordered_views']:,}、"
              f"轉單率 {r['conversion_pct']}%、平均售價 {r['avg_price']:.0f}")
    print("\n【分類】瀏覽轉單率")
    for r in db.view_log.aggregate(pipeline_category):
        print(f"  {r['_id']}：瀏覽 {r['views']:,}、下單 {r['ordered']:,}、轉單率 {r['conversion_pct']}%")
    print("\n【分析二】搜尋不到結果最多次的關鍵字")
    for r in db.search_log.aggregate(pipeline_unmet):
        kind = "平台沒有賣" if r["zero_pct"] == 100 else "有賣但當時沒開放"
        print(f"  {r['_id']}：搜尋 {r['searches']:,} 次，其中 {r['zero']:,} 次沒有結果（{r['zero_pct']}%，{r['users']:,} 人）→ {kind}")
    print("\n【分析三】各時段瀏覽量與下單")
    for r in db.view_log.aggregate(pipeline_hourly):
        print(f"  {r['_id']:02d} 點：瀏覽 {r['views']:,}、下單 {r['orders']:,}")
