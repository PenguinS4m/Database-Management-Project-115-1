-- =========================================================
-- 日期平移（PostgreSQL）
-- 把所有日期整天往後移，讓資料的「今天」變成執行當天
-- （原始資料的今天是 2026/11/30，當晚有開放中的批次與待取餐訂單）。
--
-- 用法：pgAdmin 開 ntu_food 的 Query Tool，整份執行（F5）。
--   ・一定要在「啟動後端之前」執行；後端的逾時排程用 now() 判斷，
--     先開後端的話，待取餐訂單會先被判成逾時。
--   ・預設移到今天；要指定日期，把下面的 current_date 改成例如 date '2026-12-16'。
--   ・重複執行沒關係：已經是目標日期就不會再移。
--   ・要用 postgres（超級使用者）執行，因為平移期間要暫停 trigger。
-- MongoDB 請接著執行 shift_dates.js，兩邊才會對得上。
-- =========================================================
BEGIN;

-- 暫停 trigger（含外鍵檢查）：整體平移不會改變任何資料之間的關係，
-- 但 trigger 會把「改日期」當成新的異動檢查，例如撤銷時間被改到就重算授權。
SET LOCAL session_replication_role = replica;

DO $$
DECLARE
    target date := current_date;   -- ← 要指定日期就改這裡
    base   date;
    d      integer;
BEGIN
    SELECT max(supply_date) INTO base FROM supply_batch;
    d := target - base;
    IF d = 0 THEN
        RAISE NOTICE '資料的今天已經是 %，不用平移', target;
        RETURN;
    END IF;

    UPDATE supply_batch  SET supply_date = supply_date + d;          -- 取餐時段等是 time，不用改
    UPDATE orders        SET order_time  = order_time  + make_interval(days => d);
    UPDATE status_log    SET change_time = change_time + make_interval(days => d),
                             pickup_time = pickup_time + make_interval(days => d);
    UPDATE user_role     SET granted_at  = granted_at  + make_interval(days => d),
                             revoked_at  = revoked_at  + make_interval(days => d);
    UPDATE manage_period SET granted_at  = granted_at  + make_interval(days => d),
                             revoked_at  = revoked_at  + make_interval(days => d);
    UPDATE ntu_member    SET verified_at = verified_at + make_interval(days => d);

    RAISE NOTICE '已平移 % 天：資料的今天 % → %', d, base, target;
END $$;

COMMIT;

-- 檢查：今天開放的批次數、待取餐訂單數（原始資料為 70、177）
SELECT (SELECT max(supply_date) FROM supply_batch)                                  AS 資料的今天,
       (SELECT count(*) FROM supply_batch
         WHERE supply_date = (SELECT max(supply_date) FROM supply_batch)
           AND status = '開放')                                                     AS 今天開放批次,
       (SELECT count(*) FROM orders WHERE status = '待取餐')                         AS 待取餐訂單;
