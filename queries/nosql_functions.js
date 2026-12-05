// =====================================================================
// 臺大校園剩食交易平台：NoSQL（MongoDB）分析功能
// 在 mongosh 執行：  mongosh ntu_food nosql_functions.js
// 或貼到 MongoDB Compass 的 mongosh 視窗
//
// 行為紀錄有兩個集合，格式和組員一的大量資料相同（見 database/data_generation/NoSQL設計說明.md）；
// 後端在使用者搜尋、點進品項、下單時寫入，所以大量資料和後端新產生的紀錄可以一起查：
//   search_log：每次輸入關鍵字搜尋一筆
//     { user_id: 4, session_id: "W1a2b3c4d5e6f", keyword: "便當", filters: { category: "便當" },
//       result_count: 3, searched_at: ISODate("2026-11-28T05:30:00Z"), device: "mobile" }
//   view_log：每次點進品項一筆；之後在同一個工作階段下單 → ordered: true、order_id
//     { user_id: 4, session_id: "W1a2b3c4d5e6f", batch_id: 12, item_id: 3, item_name: "雞腿便當",
//       store_id: 2, store_name: "…", category: "便當", price: 70, source: "search",
//       search_keyword: "便當", viewed_at: ISODate(...), device: "mobile", ordered: false, order_id: null }
// =====================================================================

// 建議索引：兩個分析都只篩「某段時間」。組員一建的索引都以 keyword、item_id、user_id、session_id 開頭，
// 查詢沒有指定這些欄位時用不到，會掃過整個集合
db.search_log.createIndex({ searched_at: -1 });
db.view_log.createIndex({ viewed_at: -1 });

// ---------------------------------------------------------------------
// 11. 近 7 天熱門搜尋關鍵字，以及「搜了卻沒有結果」的比例
//     零結果比例高 = 大家想買但平台上沒有 → 招商或請店家多上架這類品項
// ---------------------------------------------------------------------
printjson(db.search_log.aggregate([
  { $match: { searched_at: { $gte: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000) } } },
  { $group: { _id: { $toLower: "$keyword" },
              searches: { $sum: 1 },
              users: { $addToSet: "$user_id" },
              zero_result: { $sum: { $cond: [{ $eq: ["$result_count", 0] }, 1, 0] } } } },
  { $project: { _id: 0, keyword: "$_id", searches: 1, users: { $size: "$users" },
                zero_result_pct: { $round: [{ $multiply: [100, { $divide: ["$zero_result", "$searches"] }] }, 1] } } },
  { $sort: { searches: -1 } },
  { $limit: 20 }
]).toArray());

// ---------------------------------------------------------------------
// 12. 各品項近 7 天有幾個「不同的人」看過（轉換率的分母）
//     完整的「瀏覽 → 下單」轉換率要再和 PostgreSQL 的訂單合併，見 conversion_rate.py
// ---------------------------------------------------------------------
printjson(db.view_log.aggregate([
  { $match: { viewed_at: { $gte: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000) } } },
  { $group: { _id: "$item_id", item_name: { $first: "$item_name" },
              views: { $sum: 1 }, users: { $addToSet: "$user_id" } } },
  { $project: { _id: 0, item_id: "$_id", item_name: 1, views: 1, viewers: { $size: "$users" } } },
  { $sort: { viewers: -1 } }
]).toArray());
