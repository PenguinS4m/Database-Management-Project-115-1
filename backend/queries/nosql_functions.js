// =====================================================================
// 臺大校園剩食交易平台：NoSQL（MongoDB）分析功能
// 在 mongosh 執行：  mongosh ntu_food nosql_functions.js
// 或貼到 MongoDB Compass 的 mongosh 視窗
//
// 行為紀錄集合 behavior_logs，由後端在每次搜尋、瀏覽時寫入，一筆文件長這樣：
//   { type: "search", user_id: 4, keyword: "便當", category_id: null, store_id: null,
//     result_count: 3, ts: ISODate("2026-11-28T05:30:00Z") }
//   { type: "view", user_id: 4, batch_id: 12, item_id: 3, store_id: 2, category_id: 2,
//     ts: ISODate(...) }
// =====================================================================

// 建議索引：分析都是「某種行為 + 某段時間」
db.behavior_logs.createIndex({ type: 1, ts: -1 });

// ---------------------------------------------------------------------
// 11. 近 7 天熱門搜尋關鍵字，以及「搜了卻沒有結果」的比例
//     零結果比例高 = 大家想買但平台上沒有 → 招商或請店家多上架這類品項
// ---------------------------------------------------------------------
printjson(db.behavior_logs.aggregate([
  { $match: { type: "search", keyword: { $type: "string" },
              ts: { $gte: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000) } } },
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
printjson(db.behavior_logs.aggregate([
  { $match: { type: "view", ts: { $gte: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000) } } },
  { $group: { _id: "$item_id", views: { $sum: 1 }, users: { $addToSet: "$user_id" } } },
  { $project: { _id: 0, item_id: "$_id", views: 1, viewers: { $size: "$users" } } },
  { $sort: { viewers: -1 } }
]).toArray());
