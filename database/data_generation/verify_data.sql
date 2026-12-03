-- =========================================================
-- 還原 foodsave.backup 後的檢查（pgAdmin Query Tool 執行）
-- 一段一段選起來按 F5 執行，看下方 Data Output；
-- 第 4 段的結果在 Messages 分頁（✓ 表示正確被擋下）。
-- 不會修改任何資料。
-- =========================================================

-- 1. 各表筆數（應為 5052 / 5105 / 3384 / 21 / 50 / 50 / 10 / 159 / 47498 / 192987 / 248110 / 385797）
SELECT 'users' AS 資料表, count(*) AS 筆數 FROM users
UNION ALL SELECT 'user_role', count(*) FROM user_role
UNION ALL SELECT 'ntu_member', count(*) FROM ntu_member
UNION ALL SELECT 'store', count(*) FROM store
UNION ALL SELECT 'manage', count(*) FROM manage
UNION ALL SELECT 'manage_period', count(*) FROM manage_period
UNION ALL SELECT 'category', count(*) FROM category
UNION ALL SELECT 'meal_item', count(*) FROM meal_item
UNION ALL SELECT 'supply_batch', count(*) FROM supply_batch
UNION ALL SELECT 'orders', count(*) FROM orders
UNION ALL SELECT 'contain', count(*) FROM contain
UNION ALL SELECT 'status_log', count(*) FROM status_log;

-- 2. 每月訂單數（寒暑假應明顯較少）
SELECT to_char(order_time, 'YYYY-MM') AS 月份, count(*) AS 訂單數
FROM orders GROUP BY 1 ORDER BY 1;

-- 3. 測試帳號目前的角色（ops3 曾是營運人員，現在是商家人員）
SELECT u.email, u.user_name, r.role, r.granted_at
FROM active_user_role r JOIN users u USING (user_id)
WHERE u.email IN ('ops1@test.com', 'ops3@test.com', 's01a@test.com', 'ming@test.com', 'hua@test.com')
ORDER BY u.email, r.role;

-- 3b. ops3 的完整角色歷史（看得到已撤銷的紀錄）
SELECT r.role, r.granted_at, r.revoked_at
FROM user_role r JOIN users u USING (user_id)
WHERE u.email = 'ops3@test.com' ORDER BY r.granted_at;

-- 3c. 臺大優惠價：李小明（臺大學生）最近 5 筆明細，成交價應等於優惠價（有優惠時）
SELECT o.order_time, m.item_name, b.unit_price AS 一般價, b.member_price AS 臺大優惠價, c.deal_price AS 成交價
FROM orders o JOIN users u USING (user_id)
JOIN contain c USING (order_id) JOIN supply_batch b USING (batch_id) JOIN meal_item m USING (item_id)
WHERE u.email = 'ming@test.com' ORDER BY o.order_time DESC LIMIT 5;

-- 3d. 今天（2026/11/30）還開放預訂的批次
SELECT s.store_name, m.item_name, b.unit_price, b.member_price, b.pickup_start, b.pickup_end, b.total_qty
FROM supply_batch b JOIN meal_item m USING (item_id) JOIN store s USING (store_id)
WHERE b.status = '開放' ORDER BY b.pickup_start, s.store_name;

-- 4. 規則測試：以下都應該被資料庫擋下（看 Messages 分頁）
CREATE OR REPLACE FUNCTION pg_temp.expect_fail(test_name text, stmt text) RETURNS void AS $$
BEGIN
    EXECUTE stmt;
    RAISE EXCEPTION 'UNEXPECTED_SUCCESS';
EXCEPTION WHEN others THEN
    IF SQLERRM = 'UNEXPECTED_SUCCESS' THEN
        RAISE NOTICE '✗ %：應該被擋下，卻成功執行了', test_name;
    ELSE
        RAISE NOTICE '✓ %：被擋下（%）', test_name, SQLERRM;
    END IF;
END;
$$ LANGUAGE plpgsql;

SELECT pg_temp.expect_fail('營運人員不能再當商家人員',
  $q$INSERT INTO user_role (user_id, role) SELECT user_id, '商家人員' FROM users WHERE email = 'ops1@test.com'$q$);
SELECT pg_temp.expect_fail('店長不能向自己的店下單',
  $q$INSERT INTO orders (user_id, store_id, pickup_code) SELECT user_id, 1, 'TEST01' FROM users WHERE email = 's01a@test.com'$q$);
SELECT pg_temp.expect_fail('不能刪除有訂單的店家',
  $q$DELETE FROM store WHERE store_id = 1$q$);
SELECT pg_temp.expect_fail('優惠價不能高於一般價',
  $q$UPDATE supply_batch SET member_price = unit_price + 10 WHERE batch_id = 1$q$);
SELECT pg_temp.expect_fail('臺大身分必須是臺大信箱',
  $q$INSERT INTO ntu_member (user_id, identity, ntu_email) SELECT user_id, '學生', 'hua@gmail.com' FROM users WHERE email = 'hua@test.com'$q$);
