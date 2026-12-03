// =========================================================
// 日期平移（MongoDB）：搭配 shift_dates.sql 一起用
// 把 search_log、view_log 的時間整天往後移，讓資料的「今天」變成執行當天。
//
// 用法（擇一）：
//   ・Compass：左下角打開 >_MONGOSH，先輸入  use ntu_food  ，再把這整份貼上按 Enter
//   ・有裝 mongosh：mongosh ntu_food shift_dates.js
// 預設移到今天；要指定日期，把 target 改成例如 new Date("2026-12-16T12:00:00+08:00")。
// 重複執行沒關係：已經是目標日期就不會再移。
// 注意：要在還原備份後、啟動後端前執行（後端寫入新紀錄後，「最後一天」就會變成今天）。
// =========================================================
(function () {
  const target = new Date();                       // ← 要指定日期就改這裡
  const taipeiDay = d => Math.floor((d.getTime() + 8 * 3600 * 1000) / 86400000);  // 臺灣時間第幾天

  const last = db.view_log.aggregate([{ $group: { _id: null, t: { $max: "$viewed_at" } } }]).toArray()[0].t;
  const days = taipeiDay(target) - taipeiDay(last);
  if (days === 0) { print("資料的今天已經是目標日期，不用平移"); return; }

  const shift = f => [{ $set: { [f]: { $dateAdd: { startDate: "$" + f, unit: "day", amount: days } } } }];
  const s = db.search_log.updateMany({}, shift("searched_at"));
  const v = db.view_log.updateMany({}, shift("viewed_at"));
  print(`已平移 ${days} 天：search_log ${s.modifiedCount} 筆、view_log ${v.modifiedCount} 筆`);

  const now = db.view_log.aggregate([{ $group: { _id: null, t: { $max: "$viewed_at" } } }]).toArray()[0].t;
  print("最後一筆瀏覽（臺灣時間）：" + new Date(now.getTime() + 8 * 3600 * 1000).toISOString().replace("T", " ").slice(0, 19));
})();
