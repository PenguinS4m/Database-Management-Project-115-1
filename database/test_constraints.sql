-- =========================================================
-- 限制條件測試：故意塞錯的資料，確認會被資料庫擋下
-- 先執行 schema.sql、seed_small.sql，再執行本檔。
-- 結果看 pgAdmin 下方的 Messages 分頁：
--   ✓ = 結果符合預期   ✗ = 有問題
-- 每個測試結束都會復原，不會改到資料。
-- =========================================================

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

CREATE OR REPLACE FUNCTION pg_temp.expect_ok(test_name text, stmt text) RETURNS void AS $$
BEGIN
    EXECUTE stmt;
    RAISE EXCEPTION 'EXPECTED_SUCCESS';
EXCEPTION WHEN others THEN
    IF SQLERRM = 'EXPECTED_SUCCESS' THEN
        RAISE NOTICE '✓ %：可以正常執行', test_name;
    ELSE
        RAISE NOTICE '✗ %：應該要成功，卻被擋下（%）', test_name, SQLERRM;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- ---------- 欄位的 Check constraint ----------
SELECT pg_temp.expect_fail('01 供應總量不能是負數',
  $q$INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, order_deadline, pickup_start, pickup_end, pickup_address)
     VALUES (1, CURRENT_DATE, -1, 60, '19:30', '20:00', '21:00', 'x')$q$);

SELECT pg_temp.expect_fail('02 取餐結束不能早於開始',
  $q$INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, order_deadline, pickup_start, pickup_end, pickup_address)
     VALUES (1, CURRENT_DATE, 5, 60, '19:30', '21:00', '20:00', 'x')$q$);

SELECT pg_temp.expect_fail('03 預訂截止不能晚於取餐開始',
  $q$INSERT INTO supply_batch (item_id, supply_date, total_qty, unit_price, order_deadline, pickup_start, pickup_end, pickup_address)
     VALUES (1, CURRENT_DATE, 5, 60, '20:30', '20:00', '21:00', 'x')$q$);

SELECT pg_temp.expect_fail('04 訂單狀態只能是規定的五種',
  $q$UPDATE orders SET status = '已付款' WHERE order_id = 4$q$);

SELECT pg_temp.expect_fail('05 訂購數量必須大於 0',
  $q$UPDATE contain SET quantity = 0 WHERE order_id = 4 AND batch_id = 5$q$);

SELECT pg_temp.expect_fail('06 取消紀錄一定要有原因',
  $q$INSERT INTO status_log (order_id, seq_no, operator_id, status) VALUES (4, 2, 5, '消費者取消')$q$);

SELECT pg_temp.expect_fail('07 完成紀錄一定要有取餐時間',
  $q$INSERT INTO status_log (order_id, seq_no, operator_id, status) VALUES (4, 2, 3, '已完成')$q$);

-- ---------- Unique 與外部鍵 ----------
SELECT pg_temp.expect_fail('08 Email 不能重複',
  $q$INSERT INTO users (user_name, password, email) VALUES ('重複', 'x', 'ming@test.com')$q$);

SELECT pg_temp.expect_fail('09 取餐碼不能重複',
  $q$INSERT INTO orders (user_id, store_id, pickup_code) VALUES (4, 2, 'K7Q2M9')$q$);

SELECT pg_temp.expect_fail('10 已有品項與訂單的店家不能刪除（Restrict）',
  $q$DELETE FROM store WHERE store_id = 1$q$);

SELECT pg_temp.expect_fail('11 有訂單的帳號不能刪除（Restrict）',
  $q$DELETE FROM users WHERE user_id = 4$q$);

-- ---------- 評語修正：角色與授權 ----------
SELECT pg_temp.expect_fail('12 商家人員不能再被授予平台營運人員',
  $q$INSERT INTO user_role (user_id, role) VALUES (2, '平台營運人員')$q$);

SELECT pg_temp.expect_fail('13 營運人員不能再被授予商家人員',
  $q$INSERT INTO user_role (user_id, role) VALUES (1, '商家人員')$q$);

SELECT pg_temp.expect_ok('14 角色撤銷後可再授予另一種（林店員的歷史就是如此）',
  $q$UPDATE user_role SET revoked_at = now() WHERE user_id = 2 AND role = '商家人員' AND revoked_at IS NULL;
     INSERT INTO user_role (user_id, role) VALUES (2, '平台營運人員')$q$);

SELECT pg_temp.expect_fail('15 同一角色不能同時有兩段有效期間',
  $q$INSERT INTO user_role (user_id, role, granted_at) VALUES (4, '消費者', now() + interval '1 second')$q$);

SELECT pg_temp.expect_fail('16 撤銷時間不能早於授權時間',
  $q$UPDATE manage_period SET revoked_at = granted_at - interval '1 day' WHERE user_id = 2 AND store_id = 1$q$);

SELECT pg_temp.expect_fail('17 不是商家人員的帳號不能被授權管理店家',
  $q$INSERT INTO manage (user_id, store_id) VALUES (4, 1);
     INSERT INTO manage_period (user_id, store_id) VALUES (4, 1)$q$);

SELECT pg_temp.expect_fail('18 同一人對同一家店不能同時有兩段有效授權',
  $q$INSERT INTO manage_period (user_id, store_id, granted_at) VALUES (2, 1, now() + interval '1 second')$q$);

SELECT pg_temp.expect_ok('19 撤銷授權後再授權會新增一筆，舊紀錄保留',
  $q$UPDATE manage_period SET revoked_at = now() WHERE user_id = 2 AND store_id = 1 AND revoked_at IS NULL;
     INSERT INTO manage_period (user_id, store_id, granted_at) VALUES (2, 1, now() + interval '1 second')$q$);

SELECT pg_temp.expect_fail('20 商家人員不能向自己的店家下單',
  $q$INSERT INTO orders (user_id, store_id, pickup_code) VALUES (2, 1, 'SELF01')$q$);

SELECT pg_temp.expect_ok('21 授權已撤銷的店家可以下單（林店員對 1 號店）',
  $q$INSERT INTO orders (user_id, store_id, pickup_code) VALUES (3, 1, 'OK0001')$q$);


-- ---------- 新增：明細一致性與自動撤銷授權 ----------
SELECT pg_temp.expect_fail('22 訂單明細不能放其他店家的批次',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 4, 2, 'GAP001');
     INSERT INTO contain VALUES (99, 3, 1, 60)$q$);

SELECT pg_temp.expect_fail('23 同一張訂單的明細取餐時段必須相同',
  $q$INSERT INTO supply_batch (batch_id, item_id, supply_date, total_qty, unit_price, order_deadline, pickup_start, pickup_end, pickup_address)
       VALUES (98, 2, CURRENT_DATE, 5, 35, '15:00', '15:30', '16:00', 'x');
     INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 4, 1, 'GAP002');
     INSERT INTO contain VALUES (99, 3, 1, 50), (99, 98, 1, 35)$q$);

SELECT pg_temp.expect_ok('24 同店、同取餐時段的多個品項可以放同一張訂單',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 4, 1, 'GAP003');
     INSERT INTO contain VALUES (99, 3, 1, 50), (99, 4, 2, 35)$q$);

CREATE OR REPLACE FUNCTION pg_temp.check_auto_revoke() RETURNS void AS $$
DECLARE active_cnt int; total_before int; total_after int;
BEGIN
    SELECT count(*) INTO total_before FROM manage_period WHERE user_id = 2;
    UPDATE user_role SET revoked_at = now() WHERE user_id = 2 AND role = '商家人員' AND revoked_at IS NULL;
    SELECT count(*) INTO active_cnt  FROM active_manage  WHERE user_id = 2;
    SELECT count(*) INTO total_after FROM manage_period  WHERE user_id = 2;
    IF active_cnt = 0 AND total_after = total_before THEN
        RAISE NOTICE '✓ 25 撤銷商家人員角色後，店家授權自動撤銷且紀錄保留（有效授權 0 筆，紀錄 % 筆）', total_after;
    ELSE
        RAISE NOTICE '✗ 25 自動撤銷授權有問題（有效授權 % 筆，紀錄 % → % 筆）', active_cnt, total_before, total_after;
    END IF;
    RAISE EXCEPTION 'ROLLBACK_TEST';
EXCEPTION WHEN others THEN
    IF SQLERRM <> 'ROLLBACK_TEST' THEN RAISE NOTICE '✗ 25 發生錯誤：%', SQLERRM; END IF;
END;
$$ LANGUAGE plpgsql;
SELECT pg_temp.check_auto_revoke();

SELECT pg_temp.expect_ok('26 撤銷商家人員角色（授權跟著撤銷）後，可以向原本的店家下單',
  $q$UPDATE user_role SET revoked_at = now() WHERE user_id = 2 AND role = '商家人員' AND revoked_at IS NULL;
     INSERT INTO orders (user_id, store_id, pickup_code) VALUES (2, 1, 'SELF02')$q$);


-- ---------- 新增：臺大教職員生優惠 ----------
SELECT pg_temp.expect_fail('27 臺大優惠價不能高於原價',
  $q$UPDATE supply_batch SET member_price = 70 WHERE batch_id = 3$q$);

SELECT pg_temp.expect_fail('28 臺大身分必須用臺大信箱驗證',
  $q$INSERT INTO ntu_member (user_id, identity, ntu_email) VALUES (5, '學生', 'hua@gmail.com')$q$);

SELECT pg_temp.expect_ok('29 臺大信箱（含 g.ntu.edu.tw）可以驗證',
  $q$INSERT INTO ntu_member (user_id, identity, ntu_email) VALUES (5, '教職員', 'hua@g.ntu.edu.tw')$q$);

SELECT pg_temp.expect_fail('30 臺大學生買有優惠的批次，不能付原價',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 6, 1, 'NTU001');
     INSERT INTO contain VALUES (99, 3, 1, 60)$q$);

SELECT pg_temp.expect_ok('31 臺大學生買有優惠的批次，付優惠價',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 6, 1, 'NTU002');
     INSERT INTO contain VALUES (99, 3, 1, 50)$q$);

SELECT pg_temp.expect_fail('32 非臺大身分不能付優惠價',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 5, 1, 'NTU003');
     INSERT INTO contain VALUES (99, 3, 1, 50)$q$);

SELECT pg_temp.expect_ok('33 臺大學生買沒有優惠的批次，付原價',
  $q$INSERT INTO orders (order_id, user_id, store_id, pickup_code) VALUES (99, 6, 1, 'NTU004');
     INSERT INTO contain VALUES (99, 4, 1, 35)$q$);

-- ---------- 確認 view ----------
SELECT '目前有效的角色' AS 說明, u.user_name, r.role
FROM active_user_role r JOIN users u USING (user_id)
ORDER BY r.user_id, r.role;
