-- =========================================================
-- 匯入 gen_data.py 產生的 CSV（需用 psql 執行，在 CSV 所在的上一層資料夾）
--   psql -U postgres -d foodsave -f schema.sql
--   psql -U postgres -d foodsave -f load_data.sql
-- 匯入時 trigger 照常運作，所以資料一定符合所有規則。
-- 只用 pgAdmin 的話，直接還原 foodsave.backup 即可（不必跑本檔）。
-- =========================================================
\set ON_ERROR_STOP on
\timing on
BEGIN;
\copy users         FROM 'data/users.csv'         WITH (FORMAT csv)
\copy user_role     FROM 'data/user_role.csv'     WITH (FORMAT csv)
\copy ntu_member    FROM 'data/ntu_member.csv'    WITH (FORMAT csv)
\copy store         FROM 'data/store.csv'         WITH (FORMAT csv)
\copy manage        FROM 'data/manage.csv'        WITH (FORMAT csv)
\copy manage_period FROM 'data/manage_period.csv' WITH (FORMAT csv)
\copy category      FROM 'data/category.csv'      WITH (FORMAT csv)
\copy meal_item     FROM 'data/meal_item.csv'     WITH (FORMAT csv)
\copy supply_batch  FROM 'data/supply_batch.csv'  WITH (FORMAT csv)
\copy orders        FROM 'data/orders.csv'        WITH (FORMAT csv)
\copy contain       FROM 'data/contain.csv'       WITH (FORMAT csv)
\copy status_log    FROM 'data/status_log.csv'    WITH (FORMAT csv)

-- 自動編號調到目前最大值之後
SELECT setval(pg_get_serial_sequence('users',        'user_id'),     (SELECT max(user_id)     FROM users));
SELECT setval(pg_get_serial_sequence('store',        'store_id'),    (SELECT max(store_id)    FROM store));
SELECT setval(pg_get_serial_sequence('category',     'category_id'), (SELECT max(category_id) FROM category));
SELECT setval(pg_get_serial_sequence('meal_item',    'item_id'),     (SELECT max(item_id)     FROM meal_item));
SELECT setval(pg_get_serial_sequence('supply_batch', 'batch_id'),    (SELECT max(batch_id)    FROM supply_batch));
SELECT setval(pg_get_serial_sequence('orders',       'order_id'),    (SELECT max(order_id)    FROM orders));
COMMIT;
ANALYZE;

-- 各表筆數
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
