整理 housedb 過去 24 小時的變化，寫成給使用者的每日報告。

步驟：
1. 用 read_file 讀 ~/housedb/TASK.md 與 ~/housedb/AGENTS.md。報告內容與格式依 TASK.md 第 6 節，關注條件依第 2 節，其他要求依第 8 節，權限依第 7 節。
2. 依 listing-crawl-scheduler 的「每日報告」流程，執行 changes --hours 24 --json、queue status --json、need list --json；
   每個需求執行 need run 名稱 --since-hours 24 --json，找出新出現的物件。
3. 判斷哪些物件符合 TASK.md 第 2 節的條件：用 search 搭配對應參數（對照表在 listing-search 的第 7 步；已存成需求「我的條件」時直接 need run），再和 changes 的結果比對。
4. needs_review 大於 0 時，依 listing-dedup-review 處理待審核配對：證據足夠的用 label 判定並附 --note；證據不足的列進報告，不要猜。
5. parser_failed 大於 0，或同一平台多筆缺關鍵欄位時，在報告中提醒「需要用 listing-parser-authoring 檢查」。本次不要修改程式。
6. 目前在冷卻中時，說明原因與解除時間；不要執行 queue clear-cooldown。

找不到 TASK.md 時，用以下預設格式（台灣繁體中文，價格用「萬」、租金用「元／月」）：
- 第一行：一句話總結（新刊登、降價、下架各幾筆；擷取是否正常）
- 推定已售出／重新上架：最多 10 筆，附依據（幾個頁面在何時下架）
- 主要網址替換：只列數量
- 降價：依降幅排序，最多 10 筆
- 新刊登：只列和既有房屋合併的（同一間在多個平台）
- 下架：最多 10 筆
- 需要使用者處理的事：待確認的配對、解析問題、被擋
沒有任何變化時，只回一行「過去 24 小時沒有變化」。
