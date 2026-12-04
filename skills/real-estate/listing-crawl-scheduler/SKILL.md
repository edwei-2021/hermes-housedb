---
name: listing-crawl-scheduler
description: 要定時自動擷取房屋物件、設定列表頁來源，或處理擷取被擋與失敗通知時使用。
version: 2.0.0
author: housedb
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [real-estate, taiwan, scraping, cron, scheduling, housedb]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-db-pipeline, listing-search, listing-dedup-review, listing-parser-authoring]
---

# housedb 定時擷取

把大量擷取變成背景的例行工作：每次只抓一小批，被擋就自動暫停，下次接著做。

程式在 `${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/`（以下簡稱 `SCRIPTS`），
資料庫是 `listing-db-pipeline` 的設定值 `housedb.db_path`（以下簡稱 `DB`，預設 `~/housedb/houses.db`）。

架構：

| 元件 | 作用 |
|---|---|
| 佇列（`queue`） | 要抓的網址。物件頁會自動標準化；同一網址只會有一筆 |
| 種子（`seed`） | 定期重抓的列表頁，用來發現新物件。網址的分頁處寫 `{page}` |
| `crawl` | 從佇列抓一批（預設最多 40 頁、25 分鐘）。抓過 7 天的物件會回頭更新價格與下架狀態 |
| 排程 A：`housedb-crawl` | Hermes `--no-agent` 腳本，每 2 小時執行 `crawl`，不經過 LLM |
| 排程 B：`housedb-daily` | 每天一次的 agent 工作，整理變化並處理待審核配對 |

`crawl` 的保護機制：

- 被擋（HTTP 403/429/503、驗證碼頁）→ 立刻停止，冷卻 2 小時；連續被擋改為 6 小時、24 小時
- 逾時或空白頁 → 1、2、4 小時後重試，4 次都失敗標記為 failed
- 解析錯誤 → 直接標記 failed（重試不會好），需要修 parser
- 404、被轉址回列表頁、頁面寫已下架 → **先標記疑似下架（suspect），6 小時後再確認**；第二次仍下架才標記 gone，
  並立刻重算標的物：還有其他頁面在刊登 → 換主要網址；都下架 → 推定成交
- 物件頁會下載照片（優先使用渲染時已載入的圖片，不額外請求）並保存全頁截圖
- 鎖檔：同一個資料庫同時只會跑一個 `crawl`

## When to Use

- 使用者要定時、自動、長期蒐集物件，或一次要抓超過 30 個網址
- 使用者給列表頁或搜尋結果網址，要持續發現新物件
- 收到 `housedb-crawl` 的通知或錯誤警示（被擋、解析問題、連線錯誤）
- 使用者問擷取進度、要暫停或調整頻率
- 使用者說「依 TASK.md 同步設定」「我改了任務說明」

只抓幾個網址並立刻看結果時，用 `listing-db-pipeline` 的 `fetch` 就好。

## Quick Reference

| 目的 | 指令 |
|---|---|
| 加入網址 | `terminal(command="python3 SCRIPTS/run.py --db DB --json queue add URL1 URL2", timeout=60)` |
| 從檔案加入 | `terminal(command="python3 SCRIPTS/run.py --db DB --json queue add --file ~/housedb/urls.txt", timeout=120)` |
| 加入列表頁種子 | `terminal(command="python3 SCRIPTS/run.py --db DB --json seed add 'URL含{page}' --pages 5 --every 24", timeout=30)` |
| 種子清單 | `terminal(command="python3 SCRIPTS/run.py --db DB --json seed list", timeout=30)` |
| 停用種子 | `terminal(command="python3 SCRIPTS/run.py --db DB --json seed disable ID", timeout=30)` |
| 佇列狀態 | `terminal(command="python3 SCRIPTS/run.py --db DB --json queue status", timeout=30)` |
| 手動跑一批 | `terminal(command="python3 SCRIPTS/run.py --db DB --json crawl --max-pages 10 --max-minutes 10", timeout=900)` |
| 變化摘要 | `terminal(command="python3 SCRIPTS/run.py --db DB --json changes --hours 24", timeout=60)` |
| 失敗項目重試 | `terminal(command="python3 SCRIPTS/run.py --db DB --json queue retry-failed", timeout=30)` |
| 排程清單 | `terminal(command="hermes cron list", timeout=30)` |
| 暫停／恢復 | `terminal(command="hermes cron pause housedb-crawl", timeout=30)`、`resume` |
| 立即執行一次 | `terminal(command="hermes cron run housedb-crawl", timeout=60)` |

排程細節、吞吐量估算、不用 Hermes 時的系統排程寫法：`skill_view("listing-crawl-scheduler", "references/scheduling.md")`。

## Procedure

### 設定排程（第一次）

先讀 `~/housedb/TASK.md` 第 3、4、5 節，以那裡的值為準；TASK.md 沒寫的才用下方預設值。

1. 確認腳本已安裝：`terminal(command="test -x ~/.hermes/scripts/housedb-crawl.sh && echo ok", timeout=10)`。
   沒有的話：`terminal(command="mkdir -p ~/.hermes/scripts && cp ${HERMES_SKILL_DIR}/scripts/housedb-crawl.sh ~/.hermes/scripts/ && chmod +x ~/.hermes/scripts/housedb-crawl.sh", timeout=10)`，
   再把腳本裡 `PYTHON="${HOUSEDB_PYTHON:-python3}"` 的 `python3` 改成已安裝 Playwright 的 Python 絕對路徑（`which python3` 的結果）。
2. 手動跑一次確認環境：`terminal(command="~/.hermes/scripts/housedb-crawl.sh; echo exit=$?", timeout=1800)`。完成條件：exit 為 0。
3. **向使用者確認**：頻率（預設每天 03:00；這個時間點刻意錯開既有 02:30 的排程任務，避免同時段搶頻寬與 CPU，見決定紀錄 2026-12-04 D）、每批頁數（預設 40）、通知頻道（TASK.md 第 4、5 節）。TASK.md 沒寫通知頻道時，不要自行決定。
4. 建立兩個排程：
   - 每日抓取（03:00 錯峰；要更高頻率可改 `'every 2h'`）：
     `terminal(command="hermes cron create 'every day at 03:00' --no-agent --script housedb-crawl.sh --name housedb-crawl --deliver 頻道 --timezone Asia/Taipei", timeout=30)`
   - 每日報告的 prompt 在 `${HERMES_SKILL_DIR}/templates/daily-report-prompt.md`：
     `terminal(command="hermes cron create 'every day at 8am' \"$(cat ${HERMES_SKILL_DIR}/templates/daily-report-prompt.md)\" --skill listing-crawl-scheduler --skill listing-db-pipeline --skill listing-dedup-review --name housedb-daily --deliver 頻道 --timezone Asia/Taipei", timeout=30)`
5. `hermes cron list` 確認兩個排程都在。提醒使用者 Hermes gateway 必須常駐（`hermes gateway install`），排程才會執行。

排程中執行的 agent 不能再建立新排程，所以設定排程只能在一般對話中進行。

### 依 TASK.md 同步設定

使用者修改了 `~/housedb/TASK.md` 第 3、4、5 節後，要同步到實際狀態。**列出差異、得到確認後才套用。**

| TASK.md | 目前狀態從哪裡查 | 套用方式 |
|---|---|---|
| 3-1 列表頁（新增） | `seed list --json` | `seed add '網址' --pages N --every H --note 名稱` |
| 3-1 列表頁（啟用改成否，或整列刪除） | 同上 | `seed disable ID`（不要刪除，保留紀錄） |
| 3-2 個別物件 | `queue status --json` | `queue add 網址...`（已在佇列的會自動略過） |
| 2 關注條件 | `need list --json` | 存成需求「我的條件」：`need add 我的條件 參數... --note "TASK.md 第 2 節"`（對照表在 `listing-search`） |
| 4 多久擷取一次 | `hermes cron list` | `hermes cron edit housedb-crawl --schedule "..."`，例如「每天 0–7 點每小時」→ `"15 0-7 * * *"` |
| 4 每次最多幾頁、幾分鐘、間隔、更新天數 | `~/.hermes/scripts/housedb-crawl.sh` 裡的預設值 | 修改腳本中 `HOUSEDB_MAX_PAGES`、`HOUSEDB_MAX_MINUTES`、`HOUSEDB_DELAY`（格式 `3,6`）、`HOUSEDB_REFRESH_DAYS` 的預設值 |
| 4 照片張數、截圖 | 同上 | `HOUSEDB_MAX_PHOTOS`、`HOUSEDB_SCREENSHOT`（是 → 1，否 → 0） |
| 4 儲存空間上限 | `du -sh ~/housedb` | 不需要設定；每日報告時檢查用量，接近上限時告訴使用者 |
| 5 每日報告時間 | `hermes cron list` | `hermes cron edit housedb-daily --schedule "every day at 8am"` |
| 5 即時通知 | 腳本中 `HOUSEDB_NOTIFY` 的預設值 | 開 → `all`；關 → `errors` |
| 5 通知頻道 | `hermes cron list` | `hermes cron edit` 改 `--deliver`；不支援時，暫停舊排程、用新頻道建立新排程，確認新排程正常後再刪除舊的 |

步驟：

1. 讀 TASK.md 第 3、4、5 節與「變更紀錄」。
2. 依上表查出目前狀態，整理成「TASK.md 的值／目前的值／要做的動作」對照給使用者。
3. 值不合理時（間隔低於 3 秒、每次超過 60 分鐘、網址還是「（請貼上網址）」）先提出，不要套用。
4. 使用者確認後逐項套用，每項套用完再查一次狀態確認。
5. 在 TASK.md 的「變更紀錄」加一行：日期、套用了什麼、「已套用：是」。這是唯一可以修改 TASK.md 的情況。

### 加入列表頁種子

1. 使用者給的列表頁網址，先確認分頁參數：請使用者翻到第 2 頁，把網址貼給你，比較兩頁網址的差異，把頁碼換成 `{page}`。
2. `seed add` 時頁數從小開始（3–5 頁），`--every 24`。
3. 手動跑一次 `crawl --max-pages 5`，檢查 `discovered`：
   - 大於 0 → 種子有效。
   - 等於 0 且 `errors` 有「列表頁沒有找到任何物件連結」→ 該平台的列表可能不是用一般連結呈現，或物件網址格式和 parser 的 `DETAIL_RE` 不同。用 `--save-dir` 存下列表頁 snapshot，交給 `listing-parser-authoring` 處理。

### 處理通知

| 通知內容／結束碼 | 處理方式 |
|---|---|
| 新刊登、價格變動、下架 | 一般通知，不需處理；使用者問起時用 `search` 或 `changes` 說明 |
| 主要網址替換、推定已售出、重新上架 | 一般通知；使用者問起時用 `show 標的物ID` 說明依據 |
| 疑似下架 N 筆 | 不需處理，6 小時後會自動再確認 |
| 結束碼 3「被網站阻擋」 | 已自動冷卻，不需處理。**不要執行 `queue clear-cooldown`**，除非使用者確認網站已恢復。一週內被擋超過 3 次，建議使用者降低頻率或頁數 |
| 結束碼 1「解析問題」 | 載入 `listing-parser-authoring`，用 `queue status` 的 `recent_failed` 找出網址，依流程 A 修正後執行 `queue retry-failed` |
| 結束碼 4「連線錯誤」 | 多半是網路中斷，下一次排程會自動重試；連續多次時請使用者檢查網路 |
| 逾時（Hermes 的 script timeout） | 降低 `HOUSEDB_MAX_MINUTES`，或提高 Hermes 的 `cron.script_timeout_seconds`（預設 3600 秒） |

### 每日報告

1. 讀 `~/housedb/TASK.md`：第 2 節是關注條件，第 6 節是報告內容與格式，第 8 節是其他要求。
2. `changes --hours 24 --json` 取得新刊登、價格變動、下架、擷取統計、待審核數、解析失敗數。
3. `queue status --json` 取得佇列量與冷卻狀態。
4. 依 TASK.md 第 6 節整理；找不到 TASK.md 時，用 `templates/daily-report-prompt.md` 的預設格式。

## Pitfalls

- **`.py` 腳本不能直接給 Hermes 排程**：Hermes 會用自己的 Python 環境執行，裡面通常沒有 Playwright。一律透過 `housedb-crawl.sh`，並在裡面寫死 Python 的絕對路徑。
- **腳本必須放在 `~/.hermes/scripts/`**，`--script` 只寫檔名。
- **`--quiet` 不能拿掉**：拿掉後每次排程都會發訊息，包括「沒事」和「冷卻中」。
- **不要縮短間隔或加大批次來趕進度**。保守的預設值（每頁 3–6 秒、每 2 小時 40 頁）約每天 480 頁；先觀察一週沒有被擋，再逐步調整。
- **種子網址的 `{page}`**：不確定分頁參數時不要猜，請使用者提供第 2 頁的網址。
- **刪除排程前先暫停**：`hermes cron pause` 可以隨時恢復，`remove` 之後要重新設定。
- **TASK.md 是使用者的檔案**：只有同步設定後可以在「變更紀錄」加一行，其他內容一律不要改。發現設定有問題時，告訴使用者，請他自己改。
- **儲存空間**：每個物件頁約數 MB（照片為主）。用 `du -sh ~/housedb` 觀察；超過使用者同意的上限前先問。
  可以調低 `HOUSEDB_MAX_PHOTOS`，或設 `HOUSEDB_SCREENSHOT=0` 關閉截圖。
- **下架判斷可能誤判**：網站改版導致轉址時，大量物件可能同時被標成下架。`changes` 顯示單日下架數異常多時，先抽查幾個網址再告訴使用者。

## Verification

- `hermes cron list` 有 `housedb-crawl` 與 `housedb-daily`，狀態為啟用。
- 設定後隔天，`changes --hours 24` 的 `crawl.n` 大於 0，且 `crawl.ok` 大於 0。
- `queue status` 的 `due_now` 隨時間下降，或持續有新發現的物件進來。
