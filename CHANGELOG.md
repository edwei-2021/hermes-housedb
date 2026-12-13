# 版本紀錄

格式：每個版本列出新增、變更、修正。skill 行為有變動時，同步提高該 skill frontmatter 的 `version`。

## 2.2.0（2026-12-14）

### 新增

- **更新分層 tier**（`housedb/watch.py`、`watch` 指令）：591 自 12-12 起擋高頻覆核（全庫 7 天輪 ≈2,400 頁/日）。tier0 核心日更（`watch add`）、tier1 報告引用池週期覆核（`watch sync-reports` 掃近 30 日任務報告 URL）、tier2 長尾不主動覆核——覆核流量降約 8 倍（Ed 12-14 准，「第一招：縮小需求面」）
- `enqueue_refresh` 依 tier 分層排入；`crawl --refresh-days` 語意改為 tier1 周期（預設 7→14 天）
- `property.tier`／`tier_updated_at` 欄位（`_migrate` 冪等加欄）

### 變更

- 舊全庫 `--refresh-days` 一視同仁覆核停止；既有 refresh 相關測試改標 tier=1 表達比較池語意

## 2.1.0（2026-12-13）

### 新增

- **實價登錄層**（`housedb/txn.py`、`txn` 指令）：`transaction` 是 SQLite 保留字，表名 `txn_record`。自然鍵 (season, ttype, case_no)＝內政部案號（季內唯一實測），整列 CSV 原文存 `raw` JSON；更正登記同案號覆寫＝最新為準
- `txn import`：匯入季池 zip（買賣 `_a`／租賃 `_b` CSV，英文對照列跳過，民國日解析）；冪等，新季落地重跑即更新
- 門牌定位：`door_taipei.db`（唯讀）精準 → 同段最近號插補（gap≤6 直用、≤20 兜底，`geo_src` 標來源）；投影單源 pyproj EPSG:3826，外部驗證錨龍江路 215 號
- `txn near`：半徑查詢（含距離）；`txn match`：成交↔下架掛牌配對（gone_at 閘門＋坪數 ±10%＋樓層差 ≤1，最高分配對，命中寫 `property_event(type='txn')`）；`txn stats`
- 測試 `tests/test_txn.py` 9 篇（投影對外驗證、匯入冪等與更正覆寫、配對閘門）

## 2.0.0（2026-12-04）

重新設計資料模型：目標從「找出重複刊登」改為「資訊完整、可依需求搜尋的房地產資料庫」。

### 新增

- **標的物生命週期**（`lifecycle.py`）：主要網址（刊登中、最新刊登，出售優先）；頁面下架時換主要網址；全部下架推定已售出／已出租；重新上架；事件紀錄（`events`、`gone`）
- **完整資訊保存**：頁面快照改存壓縮檔（`snapshots/`）、全頁截圖（`screenshots/`）、照片（`media/`，依內容雜湊去重，記錄感知雜湊）
- **頁面上所有「標籤：值」**（`extract_kv`、`KNOWN_LABELS`）原樣保存並寫成屬性
- **彈性屬性**（`listing_attr`）：parser／ai／manual 三種來源，附模型、快照、信心、原文依據；`attr` 指令
- **AI 重新解析**（`ai.py`）：`ai prepare` 給 Hermes 自己讀（含截圖與照片路徑）；`ai extract` 呼叫 OpenAI 相容 API
- **依需求搜尋**：全文（FTS5 trigram）、屬性條件（`--attr "管理費<=3000"`）、類型、狀態；需求（`need`）儲存與追蹤
- **土地**：類型判斷（住宅／土地／店面／辦公／廠房／車位）、地坪比對；不同類型不合併
- **照片作為合併證據**：相同或相似照片加分
- `show`：標的物完整資料；`snapshot --raw-page`
- 新 skill：`listing-search`、`listing-ai-extract`

### 變更

- 下架改為兩段確認（疑似下架 → 6 小時後再確認）
- 已下架的頁面也參與合併（才能判斷同一標的物還有沒有其他頁面）
- crawl 下載照片時優先使用頁面渲染時已載入的圖片；排程腳本新增 `HOUSEDB_MAX_PHOTOS`、`HOUSEDB_SCREENSHOT`
- 相依套件新增 Pillow（選用）
- 資料庫結構第 2 版，不相容 1.x 的資料庫

## 1.1.0（2026-12-03）

### 新增

- `workspace/TASK.md`：給使用者編輯的任務說明（目標、關注條件、資料來源、擷取節奏、通知、報告格式、權限），安裝到 `~/housedb/TASK.md`，重新安裝不會覆蓋
- `listing-crawl-scheduler`：「依 TASK.md 同步設定」流程（列出差異、確認後套用）；每日報告依 TASK.md 的條件與格式
- `listing-db-pipeline`：TASK.md 關注條件到 `search` 參數的對照
- `crawl --notify all|errors`：可以只在發生問題時通知

### 變更

- 使用規則（`workspace/AGENTS.md`）要求每次 housedb 工作前先讀 TASK.md

## 1.0.0（2026-12-03）

第一個版本。

### 新增

- `listing-db-pipeline`：擷取 591、信義房屋物件頁 → SQLite；跨平台去重；報表；搜尋（網址、座標半徑、條件）
- `listing-parser-authoring`：新增或修正平台 parser 的流程、範本與 `inspect` 指令
- `listing-dedup-review`：審核待確認配對的判斷表、人工判定（附理由）、規則調校
- `listing-crawl-scheduler`：擷取佇列、列表頁種子、被擋自動冷卻、退避重試、下架偵測；Hermes `--no-agent` 排程腳本與每日報告
- 座標空間索引（SQLite R*Tree，不支援時退回 B-tree）
- `install.sh`（`--external`、`--no-browser`）、`tools/validate_skills.py`、GitHub Actions CI

### 效能（模擬資料）

- 10 萬筆刊登：去重 16 秒、記憶體峰值約 580 MB；半徑搜尋 2 ms、條件搜尋 21 ms

### 已知限制

- 尚未對 591、信義的真實網站執行過擷取；欄位標籤、列表頁連結格式、阻擋與下架頁面需要用真實頁面核對
- 尚未在實際的 Hermes 環境建立過排程
