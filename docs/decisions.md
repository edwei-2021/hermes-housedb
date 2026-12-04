# housedb 決定紀錄

## 2026-12-04 第 0 階段決定（Ed 12-04 已同意 1/2/3/5；第 1 階段擷取量待批）
1. 落點：本機 WSL；DB 與原始資料 `/mnt/d/h-data/housedb`（待批→已同意）。理由：Hermes/gateway 與排程都在這台；>30MB 資料上 D 碟為既有慣例。
2. Repo：`edwei-2021/hermes-housedb`，私人（Ed 12-04 確認；同日依指示建立）。
3. 每日摘要 → TG 群「購買物品及房地產諮詢」(-1004465846558)（Ed 12-04 指定）。
4. robots.txt 閘道：預設開啟（Ed 12-04 批准）。行為修正：發現目標路徑可能違反 robots → **暫停該來源、先向 Ed 說明（哪條規則、影響哪些網址、替代做法），等 Ed 決定是否遵守**；等待期間不抓該來源。Ed 的准駁記錄進本檔與事件紀錄。註：本條為 Ed 12-04 對 brief 1.3.1「任何情況不可違反」的明確修正（決定權保留給他）；robots 允許不等於網站 ToS 允許，風險註明。
5. 第 1 階段擷取量 ~100 頁（591/信義各 ~50）、間隔 3–6 秒：待 Ed 核准後開跑。
6. 其他沿用原型：3.1 A(Playwright)、3.2 gzip 快照＋截圖＋照片 hash 去重、3.3 A+B+D、3.4 屬性表、3.5 ai prepare/attr set 為主、3.6 規則計分＋人工判定、3.7 原型生命週期、3.8 SQLite 搜尋全套、3.9 SQLite＋本機檔、3.10 Hermes cron --no-agent＋每日 agent、3.11 六 skill。

## robots.txt 實測（2026-12-04 01:11，僅讀規則檔）
- www/sale/land.591.com.tw：只 `User-agent: YandexBot → Disallow: /`；其他爬蟲全放行。
- www.sinyi.com.tw：`User-agent: * → Allow: /`；Disallow 僅 `/sidredirect`、`/businesscard`（後端轉址與經紀人名片頁——後者屬 1.3.2 禁存的個資頁，本來就不會抓）。另提供官方 sitemap 清單（buy_1.xml 等），可作合法列表發現管道。
- 結論：現行範圍（物件頁＋搜尋列表頁）兩家皆允許，閘道對第 1 階段零阻礙；閘道價值在未來加來源或網站改規則時自動停並回報。

## 待辦（開工後）
- [ ] 591 parser 擴充 land.591.com.tw 土地 URL
- [x] fetch/crawl 加 robots 閘道（24h 快取、Disallow→暫停來源＋回報，2026-12-04 實作）
- [ ] 通知投遞依本環境慣例（tgwrap/hermes send）
- [ ] 第 4 階段 repo 建立與 CI

## 2026-12-04 第二批批准（改進併入 repo）

「2026-12-04 Ed 批准四項改進併入 repo：A 擷取分層（HTTP 輕通道優先、Playwright 備援，端點實測留第 1 階段）、B 接既有資產（door.db 唯讀定位＋內政部 lvr 實價/租賃匯入 price_ref）、C 坪數口徑欄位化（area_basis，單價只認權狀）、D 每日抓取排 03:00 錯峰。E 資料層統一：僅記錄，進行前須另行請示 Ed，避免影響既有任務。」

## 第1階段結算（2026-12-04，Ed 放行「是否開始第 1 階段開跑」）
- 6 批擷取共 238 頁、0 失敗、無封鎖/驗證碼；間隔維持隨機 3–6 秒（Ed 問是否拉長，答：暫不需要，出現 429/驗證碼/連續失敗會自動拉到 8–15 秒並暫停來源回報）。
- 入庫：159 標的物／178 有效刊登（591 住宅 112＋591 土地 30＋信義 36），價格覆蓋 100%（listing_snapshot）、座標 159/159、照片 4,269、快照 218。種子：591 中山/松山（SPA list＋總價帶）、591 土地台北市、信義 104/105 區。
- 實測修復（皆 PR+CI+merge）：PR#2 591 新出售/土地 URL；PR#3 信義降價 UI（舊價＋降幅%＋現價）；PR#4 信義「詳洽經紀人員」單價變體。
- 待辦：3 組去重待審核配對（`housedb review`）；4 筆疑似下架 6 小時後自動再確認。
- 排程：`housedb-daily-crawl` 03:00（no_agent，錯開 02:30 信義池）、`housedb-daily-digest` 08:30 → TG 購買群（~/.hermes/scripts/housedb_digest.sh）。
