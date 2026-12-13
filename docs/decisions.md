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

## 2026-12-04 照片一張・比對不比照片・HTML 預設不保留（Ed 決定）
- 照片：詳情頁**只抓封面 1 張**（下載與雜湊都只這 1 張；`--max-photos` 可調）。
- 去重比對**不使用照片**（移除 sha256/dHash 訊號與 shared_photos 證據）；比對改靠座標、地址、標題、坪數、價格、建號。封面照在 `housedb show` 直接顯示完整路徑（要看得到）。
- HTML 快照**預設不保留**，開關在 Ed：`--keep-html` 或環境變數 `HOUSEDB_KEEP_HTML=1` 才存（存的是瘦身版）。不存時快照留「文字＋meta＋原始 HTML sha256 溯源」；`reparse` 無 HTML 時退回文字解析（既無 HTML 也無文字才報錯）。
- 回填：`housedb compact` 新增刪 HTML 步驟（安全閘門：前後解析關鍵欄位必須相同）。實測 218 份快照 10.8→5.2 MB。
- 每筆有效刊登現況：截圖 ~490 KB＋封面 ~165 KB＋快照 ~35 KB＋結構化 ~90 KB ≈ **0.78 MB**；5 萬筆推算 ~39 GB。目前最大開銷是整頁截圖（~66%）。

## 2026-12-04 parser 欄位白名單＋導覽雜訊回填清除（Ed 決定）
- 「標籤：值」啟發式會把 591/信義頁尾導覽（客戶服務、房貸試算、北歐風…）當成欄位，實庫堆出 1.4 萬條垃圾。
- 修法：`db.PARSER_KEYS` 白名單——只有已知房地產欄名可以 `source='parser'` 入庫；AI 與人工欄位不受限。
- `extract_kv` 同時丟棄值只有標點的句子（例：HTML `公設比 → ：`），修掉 79 條「公設比：：」。
- `housedb cleanup-attrs [--dry-run]` 回填清除既有庫並重建全文索引。

## 2026-12-04 591 種子改官方列表 API 分頁（Ed 決定）
SPA 列表種子只拿第一屏（中山 1500–3500 萬在庫 33 件 vs 591 實際 1,313 件）。新增 `bff591://` 種子：走 `bff-house.591.com.tw/v1/web/sale/list` 分頁（任務 1127A 已驗證作法），一次展開價格帶內所有掛牌的詳情頁網址；每日展開只排新網址，既有件交更新輪。robots 閘道照走（bff 網域 robots.txt 404＝允許）；廣告插排不列入。先一次性回填中山＋松山住宅 1500–3500 萬。

## 2026-12-04 軟去重：重複紀錄一律保留（Ed 決定）
- 重複的標的／刊登紀錄**一律不刪**：`property.duplicated`／`listing.duplicated`，0＝主要紀錄，N＝重複、指向主要紀錄 id。
- 合併時不再物理刪除舊標的紀錄，改標記 duplicated；下架的銷售/租賃網址紀錄永不刪除。
- 搜尋預設跳過 duplicated≠0；`--all-duplicates` 才列出全部重複。重複紀錄的狀態鏡射主要紀錄。
- 主要刊登下架時，下次刷新自動由仍刊登的重複頁面接班（duplicated 重設 0，事件 duplicate_promoted）；標的層另有 promote_duplicates 晉升機制。
- 每日摘要固定回報「重複紀錄 N 筆、下架網址紀錄 M 筆」並提醒可設定清除的時間與區域（Ed 定期決定，H 不自動清）。
- 歷史限制：本開工前的旧合併已刪除重複標的列，無法回溯還原；自此之後的所有重複都保留。

## 2026-12-05 去重信心度與比對權重（Ed 決定）

軟去重下重複判斷授權由 H 執行，但新增「去重信心度」：
- `listing.dedup_confidence`／`property.dedup_confidence`：重複記錄與其主要的最高配對分；主要記錄為 NULL。
- 比對優先順序：坪數（含土地坪數，權重最高）＞ 街巷相同（同巷不同弄即逕判不同）＞ 幾房幾廳幾衛（房數差 >1 逕判不同）＞ 樓層／距離。
- 價格不作為相同與否依據：價差 >10% 只扣信心度 0.1 並註記，不否決、不拆開。
- 照片一般不比對；但封面特徵值（sha256/dHash）與其他記錄「剛好相同」視為強證據，可逕認相同（保底進自動併入區）。
- 信心度 < 0.90 → `dedup_review=1`，代表雖已標 duplicated 仍建議人工複核；`dups` 指令列出低信心清單（含地址、坪、樓、格局、價、併入對象與理由）。
- 人工/AI 判定 same → 信心度 0.95；經遞移鏈併入而無直接配對證據 → 0.80（必然進人工複核清單）。

## 2026-12-05 公設比欄位與推定口徑（Ed 決定：同意推定，須標註）
- `listing.attrs.public_ratio`＝頁面直接標示值（591/信義「公設比：XX%」，僅認含 % 的值）。
- `public_ratio_est`＝推定值，依序：①頁面「共用部分」坪數 ÷ 建坪 ②(建坪−主坪) ÷ 建坪（上限推定，含陽台與牆，偏高）。
- listing_attr 中文鍵「公設比」：直接值寫「43%」，推定值一律寫「43%（推定）」——推定不得冒充直接值。
- 產權／持分類抽取僅限任務5A 三多邊形範圍（Ed：範圍外暫時不需要）；591 URL 記錄保留，未來要補可自 URL 覆回。

## 2026-12-06 5A∪1127A 聯集全覆蓋種子（Ed 決定）
以 hermes-housedb 為共同任務 1127A 的資料層，池＝5A 與 1127A 條件聯集：台北市九區（中山/松山/大安/信義/大同/中正/萬華/內湖/文山）、全價格帶、出售＋套房出租＋車位售租＋信義雙源。實作：
- `bff591://` 新增 `xkind=8` 客戶端過濾（列表 items kind=8＝車位，參數不進 API）→ 車位出售。
- 新增 `spa591rent://` 種子：rent.591.com.tw/list SSR 列表分頁（租賃端無官方 API），`kind` 2/3/8（獨立套房/分租套房/車位）、`maxping` 列表坪數預篩（未知坪數保留，交詳情層收口）→ 套件出租＋車位出租。
- 591 詳情解析補欄（`parsers/s591.py` `_enrich_union`，全部「缺才補」不動既有 sale 路徑）：租屋 hero 徽章 rent_kind（以掛牌編號 R/Q 之後文字為準，編號前導覽選單含目錄詞會誤染）、押金週期租金補 price、樓層 N/F 格式、坪數、建物型態、地址/社區、車位 park_type、SSR 內嵌 JSON 座標（latitude/longitude 或站點三元組——車位頁沒有地圖 iframe，這是唯一座標來源）。
- 信義列表種子用 `{page}` 路徑分頁（`/buy/list/taipei-city/{zip}-zip/{page}`），先導航頁再逐頁。
- 台積電近距/獲利空間比率屬報告層，不在資料層閘門（池只掃條件、不加比率預篩，Ed 11-07 池規則）。
- 1127A 中心 3km 內士林/北投/南港由既有 cron 的 3km 掃描繼續覆蓋，不進本聯集池（Ed 未点名，避免範圍膨脹）。

## 2026-12-06 多工作程併行擷取（Ed 指令：回填提速至 ≥1200 頁/小時）
- `pick_next(claim=True)`：先挑再以 `WHERE url=? AND status IN ('pending','suspect')` 條件 UPDATE 搶佔，搶不到換下一筆；認領立即 commit（抓頁數秒期間不持 WAL 寫入鎖，否則工作程互鎖 5s busy timeout 觸頂）。不用 UPDATE…RETURNING 單步：它回傳更新後的列，會把認領前 pending/suspect 蓋掉，gone 二次確認邏輯需要原狀態（以 dict 覆寫 status 回傳）。
- 認領時 attempts+1（`_retry_later` 改用 item["attempts"] 現值）；所有失敗路徑把 status 放回 pending（退避/被擋）或 failed/paused/suspect/gone（語義態），不留leased。
- `CrawlLock` 鎖檔加 `HOUSEDB_WORKER` 後綴：多程各持各鎖；佇列安全由原子認領保證。
- 崩潰遺留 leased 超過 60 分鐘在 run() 開頭自動回收。
- 併行數 3、延遲 1,2 秒（延遲是每程各自計時；SPA 渲染 5–7s 是主要成本，3 程 ≈1200–1500 頁/時）。robot 檔每程各取一次（3 倍 robots.txt 請求，可接受）。

## 2026-12-12 直譯器同源綁定＋起跑閘門（Ed 12-12 提問「如何避免又死於 playwright 缺失」）
根因鏈：①排程腳本裸 `python3` 起 worker，直譯器隨啟動環境 PATH 漂移（tools python 有 playwright、`~/.hermes/installs` venv 沒有）②playwright 延遲載入→起跑十餘分鐘後才崩 ③電斷用同一錯 python 重啟→死迴圈。
決定（三層，一次到位）：
- **同源綁定**：`scripts/housedb_env.sh` 為唯一直譯器來源——候選依序實測 `import playwright.sync_api`，第一個通過者写入 `HOUSEDB_PYTHON`（可推導、tools python 換版不壞，不用魔法絕對路徑）。呼叫端（union_backfill／daily_crawl／resume_after_cooldown）一律 source 後用 `$HOUSEDB_PYTHON -m housedb`；純 stdlib 的輔助查詢維持裸 python3（無此依賴，不擴大釘選面）。
- **起跑閘門**：`housedb_preflight` 預檢不過→整班不起跑，T=0 告警 TG Home DM 6492216968（sysops 路由正典 12-10）。
- **崩潰特徵斷路**：同一錯誤簽名連續 2 次判環境類→收工＋告警，不再重試（網路類才配重試）。
執行序：腳本釘選於 12-12 backfill 班次收工後落地（不動運行中 bash），以預檢實跑當煙測。
## 2026-12-13 實價登錄層動工（Ed：「實價登錄動工，要跟 housedb 結合，建立在相同資料庫上」）
掛牌＝會變動會下架的廣告視角；成交登記＝永不變事實。同資料庫、獨立 `txn_record` 表（`transaction` 為 SQLite 保留字，故改名），不污染掛牌統計。
- 自然鍵 (season, ttype, case_no)＝內政部案號；115S3 台北實測 sale 5,716／rent 1,201 零重複。整列 CSV 原文存 raw JSON、不做內容去重；更正登記＝同案號 INSERT OR REPLACE 覆寫＝最新為準（新季池已合併更正檔，實測 namelist 無獨立更正檔）。
- 來源正典 `~…/h-data/lvr-cache/season/<季>.zip`（使用者下載、唯讀）；city 代碼參數化（a=台北），一季匯入 17 秒、15 季台北 5 分鐘（107,395 筆、69% 有座標；無座標多為土地／共有部分／無巷號）。
- 定位＝門牌庫精準＋同段最近號插補（≤6 直用、≤20 兜底，geo_src 標「門牌庫近號」）。投影教訓（11-13）落地：**只准 pyproj 單源**，寫死自算 Snyder 級數在驗證錨（龍江路215號→data.taipei 官方 25.056685,121.540630）偏 278m 被閘門擋下、刪除不留——雙源即座標事故溫床。
- 配對語氣定義：成交≠證明該掛牌成交，僅「疑似同一物件成交」旗標（property_event type=txn）；報告引用不得升級為「已成交」。
- 匯入冪等設計成每日重跑（新季落地自動更新），待掛進 03:00 爬蟲 cron 尾段。
