-- =====================================================================
-- 臺大校園剩食交易平台：重要 SQL 功能（報告 4.2.3 用）
--   1–6  ：一般使用者／業務經營者最常用的功能（和後端程式裡的 SQL 完全相同）
--   7–10 ：資料分析功能（11、12 是 NoSQL，見 nosql_functions.js、conversion_rate.py）
--
-- 在 pgAdmin 可以整段執行。1–6 的範例值來自 seed_small.sql，
-- 而且都包在 BEGIN … ROLLBACK 裡：只示範、不會改到資料（後端實際執行的是 COMMIT）。
-- =====================================================================


-- =====================================================================
-- 1. 【消費者】搜尋目前可訂的剩食（含即時剩餘份數、原價與臺大優惠價）
--    剩餘份數 = 供應量 − 待取餐 − 已完成；取消、逾時的不算，所以會自動釋出
-- =====================================================================
SELECT b.batch_id, m.item_name, c.category_name, s.store_name,
       b.supply_date, b.order_deadline, b.pickup_start, b.pickup_end, b.pickup_address,
       b.unit_price, b.member_price,
       b.total_qty - st.reserved - st.completed AS available
FROM supply_batch b
JOIN meal_item m ON m.item_id = b.item_id
JOIN category c  ON c.category_id = m.category_id
JOIN store s     ON s.store_id = m.store_id
LEFT JOIN LATERAL (
    SELECT COALESCE(SUM(ct.quantity) FILTER (WHERE o.status = '待取餐'), 0) AS reserved,
           COALESCE(SUM(ct.quantity) FILTER (WHERE o.status = '已完成'), 0) AS completed
    FROM contain ct JOIN orders o ON o.order_id = ct.order_id
    WHERE ct.batch_id = b.batch_id
) st ON true
WHERE b.status = '開放' AND m.status = '上架' AND s.status = '營運中'
  AND b.supply_date + b.order_deadline > LOCALTIMESTAMP          -- 還沒過預訂截止
  AND (m.item_name ILIKE '%麵包%' OR s.store_name ILIKE '%麵包%')  -- 關鍵字（後端用參數帶入）
ORDER BY b.supply_date, b.order_deadline, b.batch_id;


-- =====================================================================
-- 2. 【消費者】下單：李小明（user 4，臺大學生）在 1 號店訂批次 3 一份、批次 4 兩份
--    整段是一個交易；任何一步失敗（庫存不足、trigger 擋下）→ ROLLBACK，不會留下半張訂單
-- =====================================================================
BEGIN;
-- ① 鎖住要買的批次（依 batch_id 排序上鎖，避免死結）。別人買同一批次要等我結束
SELECT b.batch_id, b.total_qty, b.unit_price, b.member_price, b.status,
       m.item_name, m.store_id, m.status AS item_status, s.status AS store_status,
       b.supply_date + b.order_deadline <= LOCALTIMESTAMP AS closed
FROM supply_batch b
JOIN meal_item m ON m.item_id = b.item_id
JOIN store s     ON s.store_id = m.store_id
WHERE b.batch_id = ANY (ARRAY[3, 4])
ORDER BY b.batch_id
FOR UPDATE OF b;

-- ② 後端檢查：同一家店、批次開放、未過截止（程式判斷，不需要 SQL）

-- ③ 鎖到之後「另外」算剩餘份數（一定要和 ① 分開，才看得到別人剛 COMMIT 的訂單）
SELECT b.batch_id, b.total_qty - st.reserved - st.completed AS available
FROM supply_batch b
LEFT JOIN LATERAL (
    SELECT COALESCE(SUM(ct.quantity) FILTER (WHERE o.status = '待取餐'), 0) AS reserved,
           COALESCE(SUM(ct.quantity) FILTER (WHERE o.status = '已完成'), 0) AS completed
    FROM contain ct JOIN orders o ON o.order_id = ct.order_id
    WHERE ct.batch_id = b.batch_id
) st ON true
WHERE b.batch_id = ANY (ARRAY[3, 4]);

-- ④ 是不是下單當下已驗證的臺大師生（決定成交價）
SELECT 1 FROM ntu_member WHERE user_id = 4 AND verified_at <= now();

-- ⑤ 新增訂單（取餐碼由後端隨機產生；不能向自己管理的店下單 → trigger 檢查）
INSERT INTO orders (user_id, store_id, pickup_code) VALUES (4, 1, 'DEMO01')
RETURNING order_id, pickup_code;

-- ⑥ 新增明細：批次 3 有優惠價 50，批次 4 沒有 → 原價 35（trigger 會再驗證）
INSERT INTO contain (order_id, batch_id, quantity, deal_price) VALUES
    (currval(pg_get_serial_sequence('orders', 'order_id')), 3, 1, 50),
    (currval(pg_get_serial_sequence('orders', 'order_id')), 4, 2, 35);

-- ⑦ 狀態歷史第一筆
INSERT INTO status_log (order_id, seq_no, operator_id, status)
VALUES (currval(pg_get_serial_sequence('orders', 'order_id')), 1, 4, '待取餐');
ROLLBACK;  -- 示範用；後端在全部成功時 COMMIT


-- =====================================================================
-- 3. 【消費者】取消訂單：張小華（user 5）取消訂單 4（預訂截止前才可以）
-- =====================================================================
BEGIN;
-- 確認是本人的訂單、還沒過預訂截止
SELECT o.user_id, bool_or(b.supply_date + b.order_deadline <= LOCALTIMESTAMP) AS closed
FROM orders o
JOIN contain c      ON c.order_id = o.order_id
JOIN supply_batch b ON b.batch_id = c.batch_id
WHERE o.order_id = 4
GROUP BY o.user_id;

-- 有條件的更新：只有「待取餐」能被改。若同時被商家完成或系統判逾時 → 更新 0 筆 → 後端回 409
UPDATE orders SET status = '消費者取消'
WHERE order_id = 4 AND status = '待取餐'
RETURNING order_id;

-- 同一個交易裡寫狀態歷史，seq_no 接續（取消一定要有原因）
INSERT INTO status_log (order_id, seq_no, operator_id, status, reason, pickup_time)
SELECT 4, COALESCE(MAX(seq_no), 0) + 1, 5, '消費者取消', '臨時有事無法取餐', NULL
FROM status_log WHERE order_id = 4;
ROLLBACK;


-- =====================================================================
-- 4. 【商家人員】刊登明天的供應批次：陳店長（user 2）替 1 號店的起司貝果刊登 8 份
-- =====================================================================
BEGIN;
SELECT 1 FROM active_manage WHERE user_id = 2 AND store_id = 1;  -- 目前有這家店的授權嗎
SELECT store_id, status FROM meal_item WHERE item_id = 2;        -- 品項屬於這家店、而且上架中

-- pickup_address 存「刊登當下」的店家地址（快照），店家之後搬家也不影響這批的訂單
INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, member_price,
                          order_deadline, pickup_start, pickup_end, pickup_address)
SELECT 2, CURRENT_DATE + 1, 8, 35, 30, '19:30', '20:00', '21:00', s.address
FROM store s WHERE s.store_id = 1
RETURNING batch_id;
ROLLBACK;


-- =====================================================================
-- 5. 【商家人員】憑取餐碼完成取餐：林店員（user 3）在 2 號店輸入取餐碼 R2H9W4
-- =====================================================================
BEGIN;
SELECT 1 FROM active_manage WHERE user_id = 3 AND store_id = 2;
SELECT order_id, user_id FROM orders WHERE pickup_code = 'R2H9W4' AND store_id = 2;

UPDATE orders SET status = '已完成'
WHERE order_id = 4 AND status = '待取餐'
RETURNING order_id;

INSERT INTO status_log (order_id, seq_no, operator_id, status, reason, pickup_time)
SELECT 4, COALESCE(MAX(seq_no), 0) + 1, 3, '已完成', NULL, LOCALTIMESTAMP  -- 完成一定要有取餐時間
FROM status_log WHERE order_id = 4;
ROLLBACK;


-- =====================================================================
-- 6. 【平台營運人員】店家授權：授權與撤銷都只「新增／填撤銷時間」，舊紀錄保留
-- =====================================================================
-- 6a. 授權林店員（user 3）管理 1 號店：manage 第一次才新增，manage_period 每次新增一筆
BEGIN;
INSERT INTO manage (user_id, store_id) VALUES (3, 1) ON CONFLICT DO NOTHING;
INSERT INTO manage_period (user_id, store_id) VALUES (3, 1);  -- 不是商家人員 → trigger 擋
ROLLBACK;

-- 6b. 撤銷陳店長（user 2）對 1 號店的授權：先鎖店家，確認撤銷後還有別人管
BEGIN;
SELECT 1 FROM store WHERE store_id = ANY (ARRAY[1]) ORDER BY store_id FOR UPDATE;
SELECT s.store_name                     -- 查到店名 = 撤銷後會沒人管 → 後端擋下，不執行下一步
FROM store s
WHERE s.store_id = ANY (ARRAY[1]) AND s.status = '營運中'
  AND NOT EXISTS (SELECT 1 FROM active_manage am WHERE am.store_id = s.store_id AND am.user_id <> 2);
UPDATE manage_period SET revoked_at = now()
WHERE user_id = 2 AND store_id = 1 AND revoked_at IS NULL;
ROLLBACK;


-- =====================================================================
-- 7. 【分析】各店家近 30 天的剩食救援成效：供應份數、被取走份數（救援率）、營收、逾時未取
--    供應量與銷售量「分開彙總再合併」：如果直接 JOIN 再 SUM，同一批次的 total_qty
--    會因為有多筆明細而被重複加總
-- =====================================================================
WITH supply AS (
    SELECT m.store_id, COUNT(*) AS batches, SUM(b.total_qty) AS supplied
    FROM supply_batch b JOIN meal_item m ON m.item_id = b.item_id
    WHERE b.supply_date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE - 1
    GROUP BY m.store_id
), sales AS (
    SELECT o.store_id,
           SUM(c.quantity)                FILTER (WHERE o.status = '已完成')   AS rescued,
           SUM(c.quantity * c.deal_price) FILTER (WHERE o.status = '已完成')   AS revenue,
           SUM(c.quantity)                FILTER (WHERE o.status = '逾時未取') AS no_show
    FROM orders o
    JOIN contain c      ON c.order_id = o.order_id
    JOIN supply_batch b ON b.batch_id = c.batch_id
    WHERE b.supply_date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE - 1
    GROUP BY o.store_id
)
SELECT s.store_id, s.store_name, sp.batches, sp.supplied,
       COALESCE(sa.rescued, 0)                                              AS rescued,
       ROUND(100.0 * COALESCE(sa.rescued, 0) / NULLIF(sp.supplied, 0), 1)   AS rescue_rate_pct,
       COALESCE(sa.revenue, 0)                                              AS revenue,
       COALESCE(sa.no_show, 0)                                              AS no_show_qty
FROM store s
JOIN supply sp     ON sp.store_id = s.store_id
LEFT JOIN sales sa ON sa.store_id = s.store_id
ORDER BY rescue_rate_pct DESC;


-- =====================================================================
-- 8. 【分析】哪些「星期 × 取餐時段」最容易被放鳥？→ 幫商家調整取餐時段
-- =====================================================================
WITH order_slot AS (  -- 每張訂單一列（同一張訂單的明細取餐時段相同，取 MIN 即可）
    SELECT o.order_id, o.status, MIN(b.supply_date) AS supply_date, MIN(b.pickup_start) AS pickup_start
    FROM orders o
    JOIN contain c      ON c.order_id = o.order_id
    JOIN supply_batch b ON b.batch_id = c.batch_id
    WHERE o.status <> '待取餐'  -- 只看已經有結果的訂單
    GROUP BY o.order_id, o.status
)
SELECT EXTRACT(ISODOW FROM supply_date)::int AS weekday,  -- 1 = 週一 … 7 = 週日
       EXTRACT(HOUR FROM pickup_start)::int  AS pickup_hour,
       COUNT(*)                              AS orders,
       ROUND(100.0 * COUNT(*) FILTER (WHERE status = '逾時未取') / COUNT(*), 1)                  AS no_show_pct,
       ROUND(100.0 * COUNT(*) FILTER (WHERE status IN ('消費者取消', '商家取消')) / COUNT(*), 1) AS cancel_pct
FROM order_slot
GROUP BY weekday, pickup_hour
HAVING COUNT(*) >= 20  -- 樣本太少的時段不列（資料少時可先改小）
ORDER BY no_show_pct DESC, orders DESC;


-- =====================================================================
-- 9. 【分析】臺大優惠有沒有用？各分類「有優惠」vs「沒優惠」批次的售出率與售完比例
-- =====================================================================
WITH batch_sales AS (
    SELECT b.batch_id, m.category_id, b.total_qty, (b.member_price IS NOT NULL) AS has_discount,
           COALESCE(SUM(c.quantity) FILTER (WHERE o.status = '已完成'), 0) AS sold
    FROM supply_batch b
    JOIN meal_item m    ON m.item_id = b.item_id
    LEFT JOIN contain c ON c.batch_id = b.batch_id
    LEFT JOIN orders o  ON o.order_id = c.order_id
    WHERE b.supply_date < CURRENT_DATE
    GROUP BY b.batch_id, m.category_id
)
SELECT cat.category_name,
       CASE WHEN bs.has_discount THEN '有臺大優惠' ELSE '無優惠' END                AS batch_type,
       COUNT(*)                                                                    AS batches,
       ROUND(100.0 * SUM(bs.sold) / NULLIF(SUM(bs.total_qty), 0), 1)               AS sell_through_pct,
       ROUND(100.0 * COUNT(*) FILTER (WHERE bs.sold >= bs.total_qty) / COUNT(*), 1) AS sold_out_pct
FROM batch_sales bs JOIN category cat ON cat.category_id = bs.category_id
GROUP BY cat.category_name, bs.has_discount
ORDER BY cat.category_name, bs.has_discount DESC;


-- =====================================================================
-- 10. 【分析】哪些品項最搶手？用 window function 算每個批次的「累計訂購量」，
--     找出累計量達到供應量（售罄）的時間點 → 品項多常售罄、平均在截止前幾分鐘賣完
--     → 建議店家多備貨。這是最吃效能的查詢之一，適合給組員三做 EXPLAIN 與索引比較
-- =====================================================================
WITH running AS (
    SELECT c.batch_id, o.order_time,
           SUM(c.quantity) OVER (PARTITION BY c.batch_id ORDER BY o.order_time, o.order_id) AS cum_qty
    FROM contain c
    JOIN orders o ON o.order_id = c.order_id
    WHERE o.status IN ('待取餐', '已完成')
), sold_out AS (
    SELECT r.batch_id, MIN(r.order_time) AS sold_out_at
    FROM running r JOIN supply_batch b ON b.batch_id = r.batch_id
    WHERE r.cum_qty >= b.total_qty
    GROUP BY r.batch_id
)
SELECT m.item_id, m.item_name, s.store_name,
       COUNT(*)                                        AS batches,
       COUNT(so.batch_id)                              AS sold_out_batches,
       ROUND(100.0 * COUNT(so.batch_id) / COUNT(*), 1) AS sold_out_pct,
       ROUND(AVG(EXTRACT(EPOCH FROM (b.supply_date + b.order_deadline) - so.sold_out_at) / 60))
                                                       AS avg_minutes_before_deadline
FROM supply_batch b
JOIN meal_item m      ON m.item_id = b.item_id
JOIN store s          ON s.store_id = m.store_id
LEFT JOIN sold_out so ON so.batch_id = b.batch_id
WHERE b.supply_date < CURRENT_DATE
GROUP BY m.item_id, m.item_name, s.store_name
HAVING COUNT(*) >= 5  -- 至少刊登過 5 批才列入（資料少時可先改小）
ORDER BY sold_out_pct DESC, avg_minutes_before_deadline DESC NULLS LAST
LIMIT 20;
