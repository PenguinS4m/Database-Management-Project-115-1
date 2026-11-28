"""12. 【NoSQL + SQL】各品項的「瀏覽 → 下單」轉換率（近 7 天）
瀏覽紀錄在 MongoDB（behavior_logs），訂單在 PostgreSQL（orders）。
兩邊各自彙總成「每個品項幾個人」，再用 item_id 合併算轉換率。
看的人多、買的人少 → 提醒店家調整價格、照片或說明。
執行：在 backend 資料夾  python -m queries.conversion_rate"""
from datetime import datetime, timedelta, timezone

from app import db


def conversion(days: int = 7) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)

    # ① MongoDB：每個品項有幾個「不同的人」看過
    viewers = {d["_id"]: d["viewers"] for d in db.behavior_logs.aggregate([
        {"$match": {"type": "view", "ts": {"$gte": since}}},
        {"$group": {"_id": "$item_id", "users": {"$addToSet": "$user_id"}}},
        {"$project": {"viewers": {"$size": "$users"}}},
    ])}
    if not viewers:
        return []

    # ② PostgreSQL：同樣這些品項，有幾個「不同的人」下過單
    with db.pool.connection() as conn:
        rows = conn.execute("""
            SELECT m.item_id, m.item_name, s.store_name,
                   COUNT(DISTINCT o.user_id) FILTER (WHERE o.order_time >= now() - make_interval(days => %s))
                       AS buyers
            FROM meal_item m
            JOIN store s             ON s.store_id = m.store_id
            LEFT JOIN supply_batch b ON b.item_id = m.item_id
            LEFT JOIN contain c      ON c.batch_id = b.batch_id
            LEFT JOIN orders o       ON o.order_id = c.order_id
            WHERE m.item_id = ANY(%s)
            GROUP BY m.item_id, m.item_name, s.store_name
        """, [days, list(viewers)]).fetchall()

    # ③ 合併：轉換率 = 下單人數 ÷ 瀏覽人數
    for r in rows:
        r["viewers"] = viewers[r["item_id"]]
        r["conversion_pct"] = round(100 * r["buyers"] / r["viewers"], 1)
    return sorted(rows, key=lambda r: (-r["viewers"], r["conversion_pct"]))


if __name__ == "__main__":
    db.pool.open(wait=True)
    print(f"{'品項':<14}{'店家':<12}{'瀏覽人數':>8}{'下單人數':>8}{'轉換率':>8}")
    for r in conversion():
        print(f"{r['item_name']:<14}{r['store_name']:<12}{r['viewers']:>8}{r['buyers']:>8}"
              f"{r['conversion_pct']:>7}%")
    db.pool.close()
