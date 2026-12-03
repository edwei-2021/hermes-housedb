---
name: listing-dedup-review
description: housedb 有待審核配對或使用者指出合併錯誤時，判斷是否為同一標的物。
version: 2.0.0
author: housedb
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [real-estate, taiwan, dedup, entity-resolution, review, housedb]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-db-pipeline, listing-search, listing-parser-authoring, listing-crawl-scheduler]
---

# housedb 去重審核與調校

housedb 的程式在 `${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/`（以下簡稱 `SCRIPTS`），
資料庫路徑是設定值 `housedb.db_path`（以下簡稱 `DB`）。

去重流程：blocking（150 公尺內或同路段）→ 逐對計分 → 依分數由高到低合併，合併前檢查群組衝突 → 重算每個標的物的主要網址與狀態。

**合併結果會直接影響「主要網址」和「推定成交」**：兩個不同的標的物被誤併，其中一個賣掉了，系統會以為另一個頁面還在賣同一個標的物；
同一個標的物沒有被合併，其中一個頁面下架就會被誤判為推定成交。所以審核要謹慎。

已下架的頁面也會參與比對（它們仍屬於某個標的物），所以審核佇列裡可能出現已下架的頁面。
完整規則與權重：`skill_view("listing-dedup-review", "references/scoring.md")`。

| 分數 | 處理 |
|---|---|
| ≥ 0.85 | 自動合併 |
| 0.60–0.85 | 進審核佇列 |
| < 0.60 | 視為不同 |
| 任何分數但 `group_conflict = 1` | 進審核佇列 |
| 人工判定 | 永遠優先 |

## When to Use

- `dedupe` 回報 `needs_review` 大於 0
- 使用者指出兩筆被錯誤合併，或應該合併卻沒合併
- 累積了 20 筆以上的人工判定，想檢討門檻或權重

## Quick Reference

| 目的 | 指令 |
|---|---|
| 待審核清單 | `terminal(command="python3 SCRIPTS/run.py --db DB --json review", timeout=60)` |
| 判定同一間 | `terminal(command="python3 SCRIPTS/run.py --db DB --json label A B same --note '理由'", timeout=30)` |
| 判定不同 | `terminal(command="python3 SCRIPTS/run.py --db DB --json label A B different --note '理由'", timeout=30)` |
| 已有的判定（含自動分數） | `terminal(command="python3 SCRIPTS/run.py --db DB --json decisions", timeout=30)` |
| 重新去重 | `terminal(command="python3 SCRIPTS/run.py --db DB --json dedupe", timeout=300)` |
| 匯出某筆原始資料 | `terminal(command="python3 SCRIPTS/run.py --db DB --json snapshot ID --out /tmp/housedb_ID.json", timeout=30)` |
| 檢查某筆的解析細節 | `terminal(command="python3 SCRIPTS/run.py --json inspect /tmp/housedb_ID.json", timeout=60)` |

`A`、`B` 是 listing id（`review` 輸出的 `a`、`b`），不是平台物件編號。

## Procedure

1. 執行 `review --json`，逐筆讀 `detail`。
2. 每一組依 `references/review-guidelines.md` 的判斷表收集證據：
   `skill_view("listing-dedup-review", "references/review-guidelines.md")`
3. 證據足夠時執行 `label`，**`--note` 必填**，寫下具體依據（哪些欄位一致或衝突、數值是多少）。
4. 證據不足時**不要猜**。把這組列給使用者，附上兩筆的網址、關鍵欄位對照，以及你缺少哪項資訊。
5. 全部處理完執行 `dedupe`。完成條件：`needs_review` 為 0，或剩下的都已列給使用者。

### 使用者指出合併錯誤時

1. 用 `report --json` 找出兩筆的 listing id。
2. 執行 `label A B different --note '使用者指出：…'`，再執行 `dedupe`。
3. 檢查是哪個特徵讓它們被合併（`match_pair.detail`），如果是系統性問題（例如某平台座標都是門市位置），記到本 skill 的 Pitfalls，並考慮調整規則。

## 調整規則

只有在累積足夠判定、看得出系統性偏差時才調整，一次只改一個參數。

1. 執行 `decisions --json`，每筆判定都附有最近一次 `dedupe` 的 `score` 與 `detail`。
2. 找出偏差：例如判定為 different 的配對分數多數在 0.85 以上 → 門檻太低，或缺少某個否決條件；判定為 same 的配對分數多數低於 0.60 → 某個特徵權重過高或否決條件太嚴。
3. 參數位置都在 `SCRIPTS/housedb/match.py` 開頭：`AUTO_MERGE`、`REVIEW_MIN`、`BLOCK_RADIUS_M`、`WEIGHTS`、`COMPATIBLE_TYPES`。否決條件在 `score_pair()`。
4. 修改後跑 `python3 -m pytest -q SCRIPTS/tests`，再對正式資料庫跑 `dedupe`，比較前後的 `properties` 與 `needs_review`。
5. 向使用者說明改了什麼、依據是哪幾筆判定、影響了多少間房子。

## Pitfalls

- **同棟不同戶是最常見的誤判**：同棟同格局的房子坪數常常一模一樣，差別只在樓層。缺樓層的刊登最危險，系統會用 `group_conflict` 攔下來。
- **價格不能當主要證據**：同一間房子不同仲介開價可能不同，也會降價；不同戶也可能剛好同價。
- **591 的座標可能是門市**：`extra.coord_ambiguous = true` 的刊登，距離證據要打折扣。
- **不要為了清空佇列而判定**。一組錯誤的 `same` 會經由遞移把其他刊登也拖進來。
- **`label` 的 id 是 listing id**，不是平台物件編號，下指令前再核對一次。
- **出售與出租可以是同一間**，判定時不要因為 `listing_type` 不同就判 different。
- **相同照片是強證據，但不是絕對**：同一個建案的樣品屋、社區公設照片，不同戶的刊登可能共用。`detail.shared_photos` 高但樓層衝突時，以樓層為準。
- **類型不同一律不同**：住宅和土地、店面不會被合併（`veto: 標的類型不同`）。如果是 parser 把類型判斷錯了，改用 `listing-parser-authoring` 修正，不要用 `label same` 硬併。
- **判定後確認狀態**：`label` 再 `dedupe` 之後，用 `show` 確認主要網址和狀態合理（例如原本誤判的推定成交是否恢復為刊登中）。

## Verification

- `review --json` 的 `pending` 為空，或剩餘的每一組都已列給使用者。
- `decisions --json` 裡每一筆都有 `note`。
- 調整規則後測試全部通過，並已向使用者說明影響範圍。
