-- =========================================================
-- 小量測試資料（給前後端開發用）
-- 先執行 schema.sql，再執行本檔。
--
-- 測試帳號（密碼都是 test1234）：
--   ops@test.com     王營運  消費者＋平台營運人員
--   owner@test.com   陳店長  消費者＋商家人員（管理 1 號店）
--   staff@test.com   林店員  消費者＋商家人員（管理 2 號店；曾管 1 號店、曾是營運人員，已撤銷）
--   ming@test.com    李小明  消費者（臺大學生，享優惠價）
--   hua@test.com     張小華  消費者
--   yu@test.com      黃小雨  消費者（臺大學生，享優惠價）
--
-- 店家為測試用名稱，正式資料會換成臺大周邊的真實店家。
-- 批次日期用 CURRENT_DATE，所以每天執行都會有「今天」可訂的餐點。
-- =========================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- 用 crypt() 產生 bcrypt 密碼雜湊

-- ---------- 帳號 ----------
INSERT INTO users (user_id, user_name, password, email) VALUES
 (1, '王營運', crypt('test1234', gen_salt('bf')), 'ops@test.com'),
 (2, '陳店長', crypt('test1234', gen_salt('bf')), 'owner@test.com'),
 (3, '林店員', crypt('test1234', gen_salt('bf')), 'staff@test.com'),
 (4, '李小明', crypt('test1234', gen_salt('bf')), 'ming@test.com'),
 (5, '張小華', crypt('test1234', gen_salt('bf')), 'hua@test.com'),
 (6, '黃小雨', crypt('test1234', gen_salt('bf')), 'yu@test.com');

-- ---------- 角色（每個帳號預設有消費者身分）----------
INSERT INTO user_role (user_id, role, granted_at, revoked_at) VALUES
 (1, '消費者',       now() - interval '120 days', NULL),
 (1, '平台營運人員', now() - interval '120 days', NULL),
 (2, '消費者',       now() - interval '100 days', NULL),
 (2, '商家人員',     now() - interval '100 days', NULL),
 (3, '消費者',       now() - interval '90 days',  NULL),
 -- 林店員曾是營運人員，撤銷後才改當商家人員（示範角色歷史與互斥）
 (3, '平台營運人員', now() - interval '90 days',  now() - interval '60 days'),
 (3, '商家人員',     now() - interval '59 days',  NULL),
 (4, '消費者',       now() - interval '50 days',  NULL),
 (5, '消費者',       now() - interval '40 days',  NULL),
 (6, '消費者',       now() - interval '30 days',  NULL);

-- ---------- 臺大身分（李小明、黃小雨是臺大學生；張小華不是）----------
INSERT INTO ntu_member (user_id, identity, ntu_email, verified_at) VALUES
 (4, '學生', 'b12345678@ntu.edu.tw', now() - interval '45 days'),
 (6, '學生', 'r14345678@ntu.edu.tw', now() - interval '25 days');

-- ---------- 店家 ----------
INSERT INTO store (store_id, store_name, contact, address) VALUES
 (1, '測試麵包坊', '02-2363-0001', '臺北市大安區羅斯福路四段 1 號'),
 (2, '測試便當店', '02-2363-0002', '臺北市大安區辛亥路二段 2 號');

-- ---------- 授權（MANAGE ＋ 授權期間）----------
INSERT INTO manage (user_id, store_id) VALUES (2, 1), (3, 1), (3, 2);

INSERT INTO manage_period (user_id, store_id, granted_at, revoked_at) VALUES
 (2, 1, now() - interval '95 days', NULL),                        -- 陳店長管 1 號店（授權中）
 (3, 1, now() - interval '55 days', now() - interval '20 days'),  -- 林店員曾管 1 號店（已撤銷）
 (3, 2, now() - interval '19 days', NULL);                        -- 林店員現在管 2 號店

-- ---------- 分類與品項 ----------
INSERT INTO category (category_id, category_name) VALUES
 (1, '麵包糕點'), (2, '便當餐盒'), (3, '飲品'), (4, '甜點');

INSERT INTO meal_item (item_id, store_id, category_id, item_name, description, reminder) VALUES
 (1, 1, 1, '綜合麵包袋', '當日未售完的麵包 3 個，種類隨機',     '當日食用完畢'),
 (2, 1, 1, '起司貝果',   '奶油起司貝果 1 個',                   '需冷藏，隔日請加熱'),
 (3, 2, 2, '雞腿便當',   '炸雞腿、三樣配菜、白飯',               '當日食用完畢'),
 (4, 2, 2, '素食便當',   '蔬食配菜四樣、五穀飯',                 '當日食用完畢');

-- ---------- 供應批次（昨天兩批、今天三批）----------
-- member_price：臺大優惠價（空值 = 這批沒有優惠）
INSERT INTO supply_batch (batch_id, item_id, supply_date, total_qty, unit_price, member_price,
                          order_deadline, pickup_start, pickup_end, pickup_address, status) VALUES
 (1, 1, CURRENT_DATE - 1, 5, 60, 50,   '19:30', '20:00', '21:00', '臺北市大安區羅斯福路四段 1 號', '停止'),
 (2, 3, CURRENT_DATE - 1, 8, 70, NULL, '19:00', '19:30', '20:30', '臺北市大安區辛亥路二段 2 號',   '停止'),
 (3, 1, CURRENT_DATE,     6, 60, 50,   '19:30', '20:00', '21:00', '臺北市大安區羅斯福路四段 1 號', '開放'),
 (4, 2, CURRENT_DATE,     4, 35, NULL, '19:30', '20:00', '21:00', '臺北市大安區羅斯福路四段 1 號', '開放'),
 (5, 3, CURRENT_DATE,    10, 70, 60,   '19:00', '19:30', '20:30', '臺北市大安區辛亥路二段 2 號',   '開放');

-- ---------- 訂單、明細、狀態歷史 ----------
INSERT INTO orders (order_id, user_id, store_id, order_time, pickup_code, status) VALUES
 (1, 4, 1, CURRENT_DATE - 1 + time '18:10', 'K7Q2M9', '已完成'),
 (2, 5, 2, CURRENT_DATE - 1 + time '17:45', 'P3X8D1', '逾時未取'),
 (3, 6, 1, CURRENT_DATE     + time '10:05', 'B5N4T6', '消費者取消'),
 (4, 5, 2, CURRENT_DATE     + time '11:20', 'R2H9W4', '待取餐');

-- 成交單價：李小明、黃小雨是臺大學生，有優惠價的批次付優惠價；張小華付原價
INSERT INTO contain (order_id, batch_id, quantity, deal_price) VALUES
 (1, 1, 2, 50),
 (2, 2, 1, 70),
 (3, 3, 1, 50), (3, 4, 2, 35),
 (4, 5, 2, 70);

INSERT INTO status_log (order_id, seq_no, operator_id, change_time, status, reason, pickup_time) VALUES
 (1, 1, 4,    CURRENT_DATE - 1 + time '18:10', '待取餐',     NULL, NULL),
 (1, 2, 2,    CURRENT_DATE - 1 + time '20:15', '已完成',     NULL, CURRENT_DATE - 1 + time '20:15'),
 (2, 1, 5,    CURRENT_DATE - 1 + time '17:45', '待取餐',     NULL, NULL),
 (2, 2, NULL, CURRENT_DATE - 1 + time '20:30', '逾時未取',   NULL, NULL),   -- 系統自動處理
 (3, 1, 6,    CURRENT_DATE     + time '10:05', '待取餐',     NULL, NULL),
 (3, 2, 6,    CURRENT_DATE     + time '12:30', '消費者取消', '臨時有事無法取餐', NULL),
 (4, 1, 5,    CURRENT_DATE     + time '11:20', '待取餐',     NULL, NULL);

-- ---------- 把自動編號調到目前最大值之後，之後新增的資料才不會撞號 ----------
SELECT setval(pg_get_serial_sequence('users',        'user_id'),     (SELECT max(user_id)     FROM users));
SELECT setval(pg_get_serial_sequence('store',        'store_id'),    (SELECT max(store_id)    FROM store));
SELECT setval(pg_get_serial_sequence('category',     'category_id'), (SELECT max(category_id) FROM category));
SELECT setval(pg_get_serial_sequence('meal_item',    'item_id'),     (SELECT max(item_id)     FROM meal_item));
SELECT setval(pg_get_serial_sequence('supply_batch', 'batch_id'),    (SELECT max(batch_id)    FROM supply_batch));
SELECT setval(pg_get_serial_sequence('orders',       'order_id'),    (SELECT max(order_id)    FROM orders));
