---
name: listing-search
description: 使用者描述找房或找地的需求，要從資料庫搜尋、比較或追蹤符合的物件時使用。
version: 2.0.0
author: housedb
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [real-estate, taiwan, search, full-text, geo, housedb]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-db-pipeline, listing-ai-extract, listing-crawl-scheduler]
---

# 依需求搜尋房地產

把使用者用一般話描述的需求，轉成資料庫搜尋；欄位不夠時，讀快照和照片確認。

`RUN` 代表 `python3 ${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/run.py --db DB --json`，`DB` 是 `listing-db-pipeline` 的設定值 `housedb.db_path`。
搜尋以**標的物**為單位，需要先執行過 `dedupe`（`fetch` 與 `crawl` 會自動執行）。

## When to Use

- 「幫我找中山區 3 房、2,500 萬以內、有車位的電梯大樓」
- 「捷運站附近 500 公尺、可以養寵物的出租」
- 「松山區的建地，臨路 8 米以上」
- 「這個網址的物件還有誰在賣？」「之前看的那間賣掉了嗎？」
- 「每天告訴我有沒有符合條件的新物件」（儲存成需求）

## Quick Reference

| 條件 | 參數 |
|---|---|
| 地區 | `--city`、`--district`、`--road`（部分比對） |
| 位置 | `--near 緯度,經度 --radius 公尺`、`--near-property 標的物ID` |
| 類型與型態 | `--kind 住宅／土地／店面／辦公／廠房／車位`、`--type 電梯大樓／華廈／公寓／透天厝／建地／農地…` |
| 出售或出租 | `--listing-type sale／rent` |
| 價格 | `--min-price`、`--max-price`（出售沒寫單位視為萬；租金是元） |
| 面積 | `--min-ping`、`--max-ping`（土地為地坪） |
| 格局、樓層、屋齡 | `--min-rooms`、`--max-rooms`、`--floor`、`--built-after 年份` |
| 狀態 | `--status on_market`（預設）／`presumed_sold`／`presumed_rented`／`any` |
| 全文 | `--text "關鍵字 關鍵字"`（每個詞都要出現；可重複） |
| 屬性 | `--attr 車位`（有這個屬性）、`--attr "管理費<=3000"`、`--attr "使用分區=住"`（可重複） |
| 多平台 | `--multi-listing` |
| 排序與數量 | `--sort price／unit_price／ping／distance／newest／listings`、`--limit N`（0 = 全部） |
| 指定物件 | `--url URL`、`--source 591 --source-id 20810925` |

指令：`terminal(command="RUN search 條件...", timeout=120)`。
需求：`RUN need add 名稱 條件... --note "原始需求文字"`、`RUN need run 名稱 --since-hours 24`、`RUN need list`。

## Procedure

1. **拆解需求**，分成三類：
   - **有對應參數的**：地區、價格、坪數、房數、型態、樓層、屋齡、位置 → 直接用參數。
   - **可能在頁面文字或屬性裡的**：車位、管理費、朝向、使用分區、臨路寬、可養寵物 → 先用 `--attr`，沒有結果再改用 `--text`。
   - **要看內容才能判斷的**：採光、主臥有窗、格局方正、屋況 → 先用前兩類縮小範圍，再做第 4 步。
2. **先寬後窄**：先用確定的條件搜尋，看 `total`。太多（超過 50）就加條件；0 筆就放寬最不重要的條件，並告訴使用者放寬了什麼。
3. **屬性鍵名不一定一致**：各平台寫法不同（「管理費」「管理費用」）。`--attr` 的鍵是部分比對；不確定鍵名時，先對一個候選物件執行 `show` 看實際的屬性名稱。
4. **需要看內容的條件**：對候選物件（最多 10 個）執行 `listing-ai-extract` 的流程，從快照、截圖、照片判斷，並把結果寫回屬性（例如 `主臥開窗=是`）。下次同樣的需求就能直接用 `--attr` 搜尋。
5. **地名轉座標**：使用者給捷運站、學校等地名時，你需要座標。不確定時請使用者提供，或改用行政區、路段，**不要自己估計座標**。
6. **長期需求**：使用者希望持續追蹤時，用 `need add` 儲存（`--note` 記下使用者原本的說法），之後用 `need run --since-hours 24` 找新出現的物件。
7. **使用者說「符合我的條件」**：讀 `~/housedb/TASK.md` 第 2 節，依下表轉成參數；已經存成需求「我的條件」時，直接 `need run 我的條件`。

| TASK.md 第 2 節 | 參數 |
|---|---|
| 縣市、行政區、路段 | `--city`、`--district`、`--road`（多個值分開搜尋再合併） |
| 出售或出租 | `--listing-type sale／rent`；「都要」不加 |
| 總價、月租、坪數、房數 | `--min-price／--max-price`、`--min-ping／--max-ping`、`--min-rooms／--max-rooms` |
| 型態（多個） | 每個型態各搜尋一次 `--type` |
| 樓層、屋齡 | `--floor`；屋齡 N 年以內 → `--built-after (今年 − N)` |
| 中心點與半徑 | `--near 緯度,經度 --radius 公尺` |
| 其他（車位、近捷運等） | `--attr` 或 `--text`；找不到時依第 4 步判斷，回報時註明依據 |

## 回報格式

- 開頭：符合幾個標的物；有放寬或無法套用的條件要說明。
- 每個標的物一段：類型、地點、型態、樓層、坪數、房數、價格（有降價寫原價 → 現價）、**主要網址**、還有幾個其他頁面。
- 哪些條件是「依刊登文字判斷」或「AI 從照片判斷」，要標示出來，並附依據。
- 超過 10 個時只列前 10 個，說明排序方式，問使用者要不要看更多或加條件。
- 不提供購買建議；可以整理事實：價差、降幅、刊登天數、多平台刊登。

## Pitfalls

- **預設只找刊登中的**。使用者問「有沒有賣掉」「過去有哪些」時，用 `--status presumed_sold` 或 `any`。
- **全文會比對到別的物件**：頁面中的「推薦物件」「附近成交」區塊也被索引。用 `--text` 找到的，回報前用 `show` 確認關鍵字確實是在描述這個物件。
- **全文 2 個字的詞用較慢的比對方式**；可以的話用 3 個字以上（「車位」→「平面車位」）。
- **價格單位**：出售 `--max-price 2500` 是 2,500 萬；租金 `--max-price 30000` 是 3 萬元。
- **土地的坪數是地坪**，房屋是建坪；同時找房屋和土地時分開搜尋。
- **推定成交**只代表所有頁面都下架；回報時不要說成「已售出」。

## Verification

- 回報的每個標的物都符合使用者明確說出的條件；不確定的已標示。
- 儲存的需求可以用 `need run` 重現同樣的結果。
