# housedb 資料結構（第 2 版）

## 檔案

資料庫與原始資料放在同一個目錄（預設 `~/housedb/`）：

```
~/housedb/
  houses.db                                   SQLite 資料庫
  snapshots/2026/12/<raw_page_id>_<sha8>.json.gz   頁面快照：HTML、文字、meta、連結、XHR JSON、照片網址
  screenshots/2026/12/<raw_page_id>.jpg        全頁截圖
  media/ab/<sha256>.jpg                        照片，依內容雜湊去重
```

原始資料永不覆寫。解析規則修正後用 `reparse` 從快照重新解析，不必重新擷取。

## 關係

```
property（標的物）──< listing（銷售頁面）──< listing_snapshot（每次擷取的價格）
    │                     │  └──< raw_page（每次擷取的原始頁面 → 快照檔、截圖檔）
    │                     ├──< listing_attr（彈性屬性：parser／ai／manual）
    │                     └──< listing_photo >── photo（照片檔）
    └──< property_event（事件）
listing_doc／listing_fts（全文）  need（儲存的搜尋）  match_pair／match_decision（合併）
crawl_queue／crawl_seed／crawl_run／crawl_state（定時擷取）  property_rtree（空間索引）
```

## property：標的物

| 欄位 | 說明 |
|---|---|
| kind | 住宅／土地／店面／辦公／廠房／車位 |
| city, district, road, lat, lng | 地點；座標取各頁面的共識值 |
| building_type, floor, total_floors, built_year | 型態、樓層、建築年 |
| building_ping, main_ping, balcony_ping, public_ping, land_ping | 坪數；土地看 land_ping |
| rooms, halls, baths | 格局 |
| **sale_status** | `on_market` 刊登中／`presumed_sold` 推定已售出／NULL 沒有出售頁面 |
| **rent_status** | `on_market`／`presumed_rented` 推定已出租／NULL |
| status_since | 目前狀態從何時開始 |
| **primary_listing_id, primary_url** | 主要銷售頁面：刊登中、最新刊登；有出售頁面時以出售為準。全部下架時保留最後一個 |

屬性由所屬頁面投票決定。狀態與主要網址由 `lifecycle.refresh()` 維護，每次 `dedupe` 和每次確認下架時重算。

## listing：銷售頁面

| 欄位 | 說明 |
|---|---|
| source, source_id | 平台與平台物件編號，組合唯一 |
| listing_type | sale／rent |
| kind, url, title, description, agency | 類型、網址、標題、說明、仲介公司（不含個人） |
| posted_at | 頁面上的刊登或更新日期；沒有時用 first_seen 判斷「最新刊登」 |
| property_id, match_score | 所屬標的物、合併分數 |
| attrs | JSON：標準欄位（合併與搜尋用） |
| raw_attrs | JSON：頁面上所有「標籤：值」，原樣保存 |
| first_seen, last_seen | 第一次、最後一次看到 |
| is_active, gone_at, gone_reason | 是否刊登中；下架時間與原因 |

下架的頁面不刪除，留在標的物底下作為歷史與判斷依據。

## listing_attr：彈性屬性

| 欄位 | 說明 |
|---|---|
| key | 欄位名稱，例如「管理費」「車位」「廁所開窗」「使用分區」 |
| value | 原文的值 |
| num, unit | 從值取出的數字與單位（「3,200元/月」→ 3200、元/月；「1.2萬」→ 12000） |
| source | `parser`（頁面標籤值）／`ai`（模型解析）／`manual`（人工） |
| model | AI 模型名稱或判定者 |
| raw_page_id | 依據哪一份快照 |
| confidence, evidence | 信心、原文依據 |

同一頁面、同一個鍵、同一個來源只保留最新一筆。搜尋時三種來源都會用到。

## photo、listing_photo：照片

`photo` 一張照片一筆（sha256 唯一），記錄路徑、大小、尺寸、感知雜湊 dHash；`listing_photo` 記錄哪個頁面用了哪張、順序、原始網址。
相同照片出現在不同平台的頁面時，是合併的強證據。

## property_event：事件

| type | 何時產生 | detail |
|---|---|---|
| listed | 第一次建立標的物 | 所有網址 |
| primary_changed | 主要網址換了 | old_url、new_url、reason（原主要頁面已下架／有更新刊登的頁面） |
| presumed_sold／presumed_rented | 出售／出租頁面全部下架 | 每個頁面的網址、下架時間、原因 |
| relisted | 推定成交後又有頁面刊登 | 新的主要網址 |
| price_changed | 擷取到不同價格 | old、new、pct |

## raw_page：原始頁面

`url`、`listing_id`、`fetched_at`、`http_status`、`path`（快照檔）、`sha256`、`bytes`、`screenshot_path`。
解析失敗的頁面也會保存（listing_id 為 NULL），可以用 `snapshot --raw-page ID` 匯出除錯。

## listing_snapshot：價格歷史

每次擷取一筆：`fetched_at`、`price`（元）、`deposit`、`extra`（平台特有，例如信義的 `previous_price`）、`raw_page_id`。

## listing_doc、listing_fts：全文

標題、說明、所有屬性、頁面文字（前 3 萬字）。`listing_fts` 是 FTS5 trigram 索引（3 個字以上的詞），2 個字的詞改用 LIKE。

## need：需求

`name`、`args`（JSON：search 參數）、`note`（使用者原本的說法）、`last_run_at`。

## 定時擷取

| 表 | 說明 |
|---|---|
| crawl_queue | 要抓的網址；status：pending／done／failed／**suspect**（疑似下架，等待再確認）／gone |
| crawl_seed | 定期重抓的列表頁（`{page}` 分頁） |
| crawl_run | 每次執行的統計，含照片數 |
| crawl_state | 冷卻時間、連續被擋次數 |

## 合併

`match_pair`（每次 dedupe 重算的候選配對與分數）、`match_decision`（人工判定，永久保存，優先於自動分數）。

## 效能

用 `scripts/benchmark.py` 以模擬資料量測（不含快照與照片檔）：

| 銷售頁面 | 合併 | 半徑搜尋 | 條件搜尋 | 資料庫 | 記憶體峰值 | 誤併／漏併 |
|---|---|---|---|---|---|---|
| 10,000 | 1.1 s | 0.5 ms | 3.3 ms | 12 MB | 78 MB | 0／0 |
| 100,000 | 18.6 s | 2.3 ms | 27.8 ms | 127 MB | 518 MB | 0／0 |

模擬資料的雜訊比真實資料少。瓶頸在擷取（每頁約 8–12 秒）與儲存空間（每頁約數 MB，主要是照片）。
