---
name: listing-db-pipeline
description: 收到房屋或土地的銷售／租賃網址，要擷取入庫、合併同一標的物或查看標的物時使用。
version: 2.2.0
author: housedb
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [real-estate, taiwan, land, scraping, playwright, sqlite, dedup, "591", sinyi]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-search, listing-ai-extract, listing-dedup-review, listing-parser-authoring, listing-crawl-scheduler]
    config:
      - key: housedb.db_path
        description: SQLite 資料庫檔案路徑；快照、截圖、照片存在同一個目錄
        default: "~/housedb/houses.db"
        prompt: housedb 資料庫路徑
---

# 台灣房地產資料庫（housedb）

保存台灣房屋與土地的出售、出租刊登，**資訊盡量完整**，並找出同一個標的物在不同頁面的刊登。

程式在 `${HERMES_SKILL_DIR}/scripts/`（以下用 `RUN` 代表 `python3 ${HERMES_SKILL_DIR}/scripts/run.py --db DB --json`，`DB` 是設定值 `housedb.db_path`）。

## 核心觀念

| 名詞 | 說明 |
|---|---|
| 銷售頁面（listing） | 某平台上的一筆刊登，一個網址。出售或出租 |
| 標的物（property） | 實體的房屋或土地。同一個標的物可以有多個銷售頁面 |
| 主要網址 | 標的物仍在刊登中的頁面裡，**最新刊登**的那一個；有出售頁面時以出售為準 |
| 狀態 | 出售：刊登中／**推定已售出**；出租：刊登中／**推定已出租** |
| 事件 | 新標的物、主要網址替換、推定成交、重新上架、價格變動，全部有時間與依據 |

**下架的處理**：某個頁面下架時，如果同一標的物還有其他頁面在刊登，主要網址換成其中最新刊登的；
全部下架時推定已成交。「推定」是因為下架也可能是撤銷委託，要確認成交需要實價登錄等外部資料。

**資訊保存三層**，全部可以回溯：

1. 原始資料：頁面快照（HTML、文字、XHR JSON）、全頁截圖、照片。存成檔案，永不覆寫
2. 解析結果：標準欄位（價格、坪數、樓層……），以及頁面上**所有**「標籤：值」
3. 彈性屬性：parser、AI、人工補充的任何欄位，記錄來源、模型、信心、原文依據

## When to Use

- 使用者給一或多個物件網址，要整理、比較、存進資料庫
- 使用者問某個標的物的完整資訊、在哪些平台刊登、價格歷史、是否已成交
- 要重新去重、重新解析、匯出資料

其他情況：依需求找物件 → `listing-search`；要從頁面找出沒有的欄位 → `listing-ai-extract`；
大量或定時擷取 → `listing-crawl-scheduler`；不支援的網站或欄位抓錯 → `listing-parser-authoring`；
審核「是不是同一個標的物」→ `listing-dedup-review`。

## Quick Reference

| 目的 | 指令 |
|---|---|
| 擷取網址（含照片、截圖）並合併 | `terminal(command="RUN fetch URL1 URL2", timeout=900)` |
| 標的物完整資料 | `terminal(command="RUN show 標的物ID", timeout=60)` |
| 用網址找標的物 | `terminal(command="RUN search --url URL", timeout=60)` |
| 事件（最近 24 小時） | `terminal(command="RUN events --hours 24", timeout=60)` |
| 手動標記下架 | `terminal(command="RUN gone 頁面ID --reason '使用者告知已成交'", timeout=60)` |
| 重新合併 | `terminal(command="RUN dedupe", timeout=600)` |
| 重新解析所有快照 | `terminal(command="RUN reparse", timeout=1800)` |
| 匯出 CSV | `terminal(command="RUN report --csv ~/housedb/exports/all.csv", timeout=300)` |
| 已支援的平台 | `terminal(command="RUN sites", timeout=30)` |
| 實登匯入（季池，冪等） | `RUN txn import --city a`（全季可達 10 分鐘，用 background） |
| 實登半徑查詢 | `RUN txn near --lat 25.0567 --lng 121.5406 --km 1 [--ttype sale] --json` |
| 成交↔下架掛牌配對 | `RUN txn match [--max-days 90]` |

`fetch` 的選項：`--no-photos`、`--no-screenshot`、`--no-dedupe`。結束碼：0 成功、1 部分失敗、2 參數錯誤。

## Procedure

1. **首次使用**：
   `terminal(command="python3 -m pip install -r ${HERMES_SKILL_DIR}/scripts/requirements.txt && python3 -m playwright install chromium", timeout=900)`
   `terminal(command="python3 -m pytest -q ${HERMES_SKILL_DIR}/scripts/tests", timeout=600)`，完成條件：全部通過。
2. **擷取**：`fetch` 處理使用者給的網址。超過 30 個網址改用 `listing-crawl-scheduler` 的佇列。
3. **檢查**：每筆的 `missing`（缺的關鍵欄位）、`raw_attrs`（抓到幾組標籤值）、`photos`。
   - `沒有對應的 parser` 或同平台大量缺欄位 → `listing-parser-authoring`
   - 個別缺欄位是正常的；需要時用 `listing-ai-extract` 從快照補
4. **合併**：`fetch` 預設會自動合併。`needs_review` 大於 0 時 → `listing-dedup-review`。
5. **回報**：用 `show` 或 `search --url` 取得標的物資料。

## 回報格式

- 每個標的物：類型、地點（行政區＋路段）、型態、樓層、坪數（土地寫地坪）、房數、狀態、**主要網址**。
- 列出所有銷售頁面：平台、價格、刊登中或已下架；有降價時寫「原價 → 現價（降幅）」。
- 狀態是推定時，一定要說「推定」並說明依據（例如「3 個頁面都在 12/02 下架」）。
- 價格以「萬」、租金以「元／月」、面積以「坪」表示。
- 頁面資訊互相矛盾時（用途、樓層、坪數），提醒使用者以謄本或使用執照為準。

完整範例：`skill_view("listing-db-pipeline", "examples/walkthrough.md")`。
資料表與檔案結構：`skill_view("listing-db-pipeline", "references/schema.md")`。

## 實價登錄層（transaction／Ed 12-13 動工）

掛牌是會變動、會下架的廣告視角；成交登記是永不變的事實——分開存放才不污染掛牌統計。

- 表 `txn_record`（`transaction` 是 SQLite 保留字，故改名）。自然鍵 (season, ttype,
  case_no)＝內政部案號，季內唯一實測；整列原文存 `raw` JSON，不做內容去重；
  更正登記＝同案號 INSERT OR REPLACE 覆寫＝最新為準（新季池已合併更正檔）。
- 來源正典：`/mnt/d/h-data/lvr-cache/season/<季>.zip`（使用者下載、唯讀）內
  `{city}_lvr_land_a.csv`（買賣）／`_b.csv`（租賃）。CSV 第二列英文對照必跳；
  民國日 7 碼、建築完成 7 碼（3 碼民國年）。租賃 `total`＝月租、`park_price`
  勿併入單價（「月租8000元/月」類行銷話術在 parser 層已標，見 decisions）。
- 座標：`door_taipei.db` 門牌庫精準→同段最近號插補（gap≤6 直用、≤20 兜底，
  `geo_src` 標來源）。投影單源 pyproj EPSG:3826→4326，禁第二套實作（座標教訓
  11-13）；外部驗證錨：龍江路 215 號 → (25.056685,121.540630)。
- 配對（`txn match`）：成交日往前 0～max_days 有 `gone_at` 的刊登 × 坪數 ±10%
  × 樓層差 ≤1；一成交只配最高分，<0.55 留 NULL 不硬配；命中寫
  `property_event(type='txn')` 旗標。成交≠該掛牌成交，僅為「疑似同一物件成交」，
  報告引用需保留此語氣。

## 更新分層 tier（第一招「縮小需求面」，Ed 12-14 准）

591 自 12-12 起對高頻覆核擋鎖（全庫 7 天輪 ≈ 2,400 頁/日）。覆核流量依 `property.tier` 分層：

| tier | 意義 | 覆核週期 | 怎麼進入 |
|---|---|---|---|
| 0 | 核心追蹤（watchdog 標的） | 每日（上限 60 頁） | `housedb watch add --source 591 --source-id <碼> --tier 0` |
| 1 | 報告引用比較池 | `crawl --refresh-days`（預設 14 天） | `housedb watch sync-reports`（掃近 30 日任務報告的 591 詳情頁 URL） |
| 2 | 長尾 | 不主動覆核 | 預設；被報告引用後 sync 升入 1 |

- 新任務跑完報告後執行一次 `watch sync-reports`，報告引用的物件就會進入週期覆核。
- 報告目錄清單在 `watch.py` 的 `REPORT_DIRS`（新任務目錄要登記）；備份目錄（路徑含 bak）自動排除。
- 產出量級：tier1 ≈ 3.7k → 260 頁/日＋tier0 個位數，對照原全庫輪降約 8 倍。

## Pitfalls

- **不要直接改 SQLite，不要刪檔案**。寫入一律透過 `run.py`；`snapshots/`、`screenshots/`、`media/` 是重新解析的唯一來源。
- **已下架的頁面不會被刪除**。它們留在標的物底下，用來判斷「還有沒有其他頁面在賣」。
- **推定成交不等於成交**。回報時用「推定已售出」，不要說「已售出」。
- **主要網址會變**。給使用者網址時，以 `show` 的最新結果為準，不要沿用舊對話中的網址。
- **591 的模板字串**：頁面沒渲染完時文字會有 `${price}`；parser 有 meta 備援。大量出現代表頁面改版。
- **591 一頁兩組座標**（物件與門市）。兩組都保留，由合併階段取共識。
- **頁面文字含其他物件**：「推薦物件」「附近成交」區塊也在快照和全文索引裡。用全文搜尋找到的結果，要用 `show` 確認。
- **儲存空間**：每個銷售頁面約數 MB（照片為主）。資料多時用 `--no-screenshot` 或 crawl 的 `--max-photos` 降低用量，先問使用者。
- **個資**：不要把經紀人姓名、電話寫進屬性、報告或測試資料。

## Verification

- `show` 的每個銷售頁面都有快照（`snapshots` 至少 1 份）。
- 使用者給的每個網址都出現在 `ingested` 或 `failed`。
- 有多個頁面的標的物，主要網址指向刊登中且最新刊登的頁面。

## 維護這個 skill

發現平台改版或新的失敗模式時，在 Pitfalls 補一條，註明日期與平台。程式行為的修改要同步更新 `scripts/tests/`。
