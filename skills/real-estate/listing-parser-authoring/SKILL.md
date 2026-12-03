---
name: listing-parser-authoring
description: housedb 遇到未支援的平台或欄位大量缺漏時，新增或修正平台 parser。
version: 2.0.0
author: housedb
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [real-estate, taiwan, parser, scraping, regex, housedb]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-db-pipeline, listing-dedup-review, listing-crawl-scheduler, listing-ai-extract]
---

# housedb 平台 parser 撰寫與維護

housedb 的程式放在同分類的 `listing-db-pipeline` skill 裡：

- 程式目錄：`${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/`（以下簡稱 `SCRIPTS`）
- parser 目錄：`SCRIPTS/housedb/parsers/`，每個平台一個模組，例如 `s591.py`、`sinyi.py`
- 範例 snapshot：`${HERMES_SKILL_DIR}/../listing-db-pipeline/examples/fixtures/`（以下簡稱 `FIXTURES`）

如果路徑不存在，先用 `skill_view("listing-db-pipeline")` 取得它的 `[Skill directory: ...]`。

parser 的輸入是 snapshot（渲染後文字、HTML、meta、iframe、連結、XHR JSON），輸出是統一格式的 listing dict。
解析分兩部分：

1. **標準欄位**：依各平台 `LABELS` 的「標籤 + 值」取出價格、坪數、樓層等，用於合併與搜尋。平台改版時通常只要調整 `LABELS`。
2. **頁面上所有「標籤：值」**（`raw_attrs`）：由 `base.extract_kv()` 從 HTML 表格、定義清單、冒號格式、上下兩行格式通用抽取，原樣保存，
   並寫成 parser 來源的屬性。常見欄位名稱在 `base.KNOWN_LABELS`；遇到新的常見欄位抓不到時，加進這個清單。

另外會判斷標的類型（`kind`：住宅／土地／店面……，只看型態、標題、用途）、刊登日期（`posted_at`）、說明文字（`description`）。

## When to Use

- `fetch` 或 `ingest` 回報 `沒有對應的 parser`
- 同一平台大部分刊登都缺 `price`、`floor`、`building_ping` 等關鍵欄位
- 使用者要求支援新網站
- `inspect` 顯示標籤命中了，值卻是 `${...}` 模板字串或錯誤內容

## Quick Reference

| 目的 | 指令 |
|---|---|
| 看解析細節 | `terminal(command="python3 SCRIPTS/run.py --json inspect SNAPSHOT.json", timeout=60)` |
| 擷取到暫存 DB | `terminal(command="python3 SCRIPTS/run.py --db /tmp/probe/probe.db --json fetch --no-dedupe URL", timeout=300)` |
| 匯出暫存 DB 的快照 | `terminal(command="python3 SCRIPTS/run.py --db /tmp/probe/probe.db --json snapshot 頁面ID --out /tmp/probe/snap.json", timeout=30)` |
| 跑測試 | `terminal(command="python3 -m pytest -q SCRIPTS/tests", timeout=300)` |
| 修改後重算正式資料庫 | `terminal(command="python3 SCRIPTS/run.py --db DB --json reparse", timeout=300)` |
| 新平台範本 | `${HERMES_SKILL_DIR}/templates/site_parser.py` |
| 測試範本 | `${HERMES_SKILL_DIR}/templates/test_site.py` |

snapshot 格式與正規化函式：`skill_view("listing-parser-authoring", "references/snapshot-format.md")`。

## Procedure

### A. 修正既有平台

1. 取得一個真實 snapshot：正式資料庫裡已有的頁面用 `snapshot 頁面ID --out 檔案` 匯出；新頁面用上表的「擷取到暫存 DB」再匯出。
2. 執行 `inspect --json`，看三個地方：
   - `label_hits`：哪些欄位「未命中」，或命中了但 `raw` 值不對
   - `parsed.raw_attrs`：頁面上抓到的所有「標籤：值」；重要欄位不在裡面時，檢查 `KNOWN_LABELS` 或頁面排版
   - `parsed.kind`：標的類型是否正確（土地被判成住宅會導致合併錯誤）
   - `missing_key_fields`：缺了哪些去重需要的欄位
   - `text_preview`：頁面實際的文字排版
3. 依症狀處理：
   - **標籤改名**（例如「總價」變成「售價」）→ 在該模組的 `LABELS` 對應清單加上新標籤，舊的保留。
   - **值是 `${...}`** → 頁面沒渲染完。先看 snapshot 的 `xhr` 有沒有包含該欄位的 JSON；有的話在 parser 裡直接讀 JSON（比解析文字穩定）。
   - **整段文字幾乎是空的** → 被擋或遇到驗證碼，停下來告知使用者，不要改 parser。
   - **數值格式特殊**（例如 m²、「約」、「起」）→ 優先擴充 `normalize.py` 的函式，並補單元測試。
4. 把這個 snapshot 存成 fixture（見下方「Fixture 規則」），在 `SCRIPTS/tests/` 加測試，鎖定修正後的結果。
5. 跑全部測試。完成條件：全部通過。
6. 對正式資料庫執行 `reparse`，再執行 `dedupe`。

### B. 新增平台

1. 用「擷取到暫存 DB」抓 2–3 個該平台的物件頁，包含出售、出租、土地各一（如果有）。
   這一步會回報 `沒有對應的 parser`，這是預期的；快照仍會存下來，`failed` 裡有 `raw_page_id`。
   用 `snapshot --raw-page 原始頁面ID --out /tmp/probe/snap.json` 匯出。
2. 讀 snapshot 的 `text`，找出各欄位的標籤文字。
3. 複製範本：`cp ${HERMES_SKILL_DIR}/templates/site_parser.py SCRIPTS/housedb/parsers/<平台>.py`，填入：
   - `register` 的名稱與網址判斷
   - `LABELS`（鍵必須是 `base.LABEL_KEYS` 之一，否則載入時報錯）
   - `source_id` 的網址 regex、出售／出租判斷
   模組檔名不能以底線開頭，否則不會被自動載入。
4. 執行 `inspect` 反覆調整，直到 `missing_key_fields` 只剩頁面本來就沒有的欄位。
5. 用 `${HERMES_SKILL_DIR}/templates/test_site.py` 建測試、存 fixture、跑全部測試。
6. 執行 `sites` 確認平台已註冊，再回到 `listing-db-pipeline` 的流程。

## Fixture 規則

- 存到 `FIXTURES/<平台>_<物件編號>.json`。
- 刪掉 `html` 欄位（太大，parser 也不用），`links` 只留地圖相關的連結。
- **移除個資**：經紀人姓名、手機、LINE ID 從 `text` 刪除或改成「某某」。
- 不要把合成資料偽裝成真實資料；合成的 fixture 檔名用 `synthetic_` 開頭。

## Pitfalls

- **標籤前綴衝突**：`field()` 要求標籤前面是行首或空白，所以「樓層」不會誤中「總樓層」。但如果頁面的特色標籤用空白分隔（例如「近捷運 陽台 景觀」），「陽台」仍可能命中錯的位置。用 `inspect` 的 `label_hits` 確認命中的值是否合理。
- **第一個命中就停**：`LABELS` 清單依序嘗試，越精確的標籤放越前面。
- **不要改 `base.field()` 的行為**來遷就單一平台，會影響所有平台。需要特殊規則時寫在該平台模組裡。
- **坪數定義**：分清楚「權狀坪數」「主建物」「主+陽」「含車位」。不確定時放進 `extra`，不要硬塞進 `building_ping`，否則去重的坪數比對會出錯。
- **座標**：只收台灣範圍內的座標（`normalize.valid_tw_coord`）。門市地圖的座標也會被收進來，這沒關係，去重會取共識。
- **屋齡**：一律透過 `built_year_from_age` 換成建築年，基準是 snapshot 的 `fetched_at`。
- **`DETAIL_RE`**：新平台要提供物件頁網址的 regex，`crawl` 才能從列表頁找出物件、並標準化網址（去掉查詢參數）。
- **土地物件**：型態要能正規化成建地、農地等（`normalize.BUILDING_TYPES`），`kind` 才會是土地；土地的面積填 `land_ping`。

## Verification

- `python3 -m pytest -q SCRIPTS/tests` 全部通過，且有新 fixture 的測試。
- 對新的 snapshot 執行 `inspect`，`price`、`building_ping`、`road` 或 `coords` 至少要有值。
- `sites` 列出新平台。
- `reparse` 的 `failed` 為空。

## 維護這個 skill

修好一個平台改版後，在 Pitfalls 補一條，註明日期、平台和改了什麼標籤，下次遇到同類問題可以直接參考。
