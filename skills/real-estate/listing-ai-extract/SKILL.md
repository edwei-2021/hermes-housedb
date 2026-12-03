---
name: listing-ai-extract
description: 要從已保存的銷售頁面快照、截圖或照片中，找出資料庫還沒有的欄位資訊時使用。
version: 2.0.0
author: housedb
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [real-estate, taiwan, llm, extraction, vision, housedb]
    category: real-estate
    requires_toolsets: [terminal]
    related_skills: [listing-db-pipeline, listing-search]
---

# AI 重新解析銷售頁面

每個銷售頁面都保存了完整快照（HTML、文字）、全頁截圖和照片。固定欄位沒有的資訊（車位類型、廁所開窗、使用分區、屋況……），
可以事後從這些原始資料找出來，寫成**彈性屬性**，之後就能用 `listing-search` 的 `--attr` 搜尋。

`RUN` 代表 `python3 ${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/run.py --db DB --json`。

## When to Use

- 使用者的需求涉及資料庫沒有的欄位，而且候選物件不多（10 個以內）
- 使用者要求「把所有物件的車位資訊補齊」這類批次工作
- 某平台的 parser 抓不到某個欄位，但頁面上明明有

## 兩種做法

| 做法 | 適合 | 費用 |
|---|---|---|
| A. 你自己讀：`ai prepare` → 閱讀 → `attr set` | 少量頁面；需要看照片或截圖判斷 | 用你目前的對話額度 |
| B. 批次 API：`ai extract` | 大量頁面、只看文字 | 另外的 API 費用；需要設定環境變數 |

## Quick Reference

| 目的 | 指令 |
|---|---|
| 準備解析資料 | `terminal(command="RUN ai prepare 頁面ID --fields 車位,廁所開窗", timeout=60)` |
| 寫回一筆屬性 | `terminal(command="RUN attr set 頁面ID 鍵 值 --source ai --model 你的模型 --raw-page 快照ID --confidence 0.9 --evidence '原文'", timeout=30)` |
| 查看屬性 | `terminal(command="RUN attr list 頁面ID", timeout=30)` 或 `attr list --property 標的物ID` |
| 刪除錯誤屬性 | `terminal(command="RUN attr delete 頁面ID 鍵 --source ai", timeout=30)` |
| 批次（指定頁面） | `terminal(command="RUN ai extract --listing 12 --listing 15 --fields 車位", timeout=1800)` |
| 批次（補缺的） | `terminal(command="RUN ai extract --missing 車位 --limit 20", timeout=1800)` |
| 找某標的物的頁面 ID | `terminal(command="RUN show 標的物ID", timeout=60)` |

做法 B 需要環境變數：`HOUSEDB_LLM_BASE_URL`（OpenAI 相容端點）、`HOUSEDB_LLM_MODEL`、需要時 `HOUSEDB_LLM_API_KEY`。

## Procedure

### 做法 A：自己讀

1. `ai prepare 頁面ID [--fields ...]`：輸出包含任務說明、已有欄位、頁面文字、截圖與照片的檔案路徑、寫回指令格式。
2. 閱讀頁面文字。需要看圖時（格局、採光、屋況、照片中的文字），用你的看圖工具開啟列出的截圖或照片路徑。
3. 每找到一項，用 `attr set` 寫回：
   - `--source ai`、`--model` 填你的模型名稱
   - `--raw-page` 填 prepare 輸出中的快照 ID
   - `--evidence` 填原文依據（從照片判斷時寫「照片 3：主臥有對外窗」）
   - `--confidence`：原文明確寫出 0.9 以上；從照片推斷 0.6–0.8；不確定就不要寫
4. 完成條件：`attr list` 看得到新屬性，`listing-search` 用 `--attr` 搜得到。

### 做法 B：批次 API

1. 先估算數量：`--limit` 設定上限；超過 20 個頁面時程式會要求 `--yes`。**超過 20 個要先問使用者**（會產生 API 費用）。
2. 執行後看 `errors`；常見原因是端點設定錯、模型不支援 JSON 輸出。
3. 抽查 3 筆結果：`attr list 頁面ID`，對照 `evidence` 是否真的出現在頁面上。

## 鍵名規則

- 用台灣常見的說法，簡短：`管理費`、`車位`、`車位類型`、`廁所開窗`、`主臥開窗`、`使用分區`、`臨路寬`、`可養寵物`。
- 是非題的值寫 `是`／`否`；數值保留單位（`3,200元/月`、`8米`），程式會自動取出數字供比較。
- 已經有 parser 屬性用的鍵名時，沿用同一個鍵名（先 `attr list` 看）。

## Pitfalls

- **只根據這個物件的內容**：頁面中的「推薦物件」「附近成交」「類似物件」是別的物件，不要抽。
- **不要寫入個資**：經紀人姓名、手機、LINE。批次模式會自動過濾手機號碼，自己讀時要自己注意。
- **人工屬性優先**：`--source manual` 的屬性代表使用者確認過；和 AI 屬性衝突時以人工為準，不要覆蓋。
- **照片判斷不確定性高**：照片可能不是這個物件（廣告圖、社區公設），信心要給低一些，依據要寫清楚是哪張照片。
- **快照是當時的內容**：物件資訊可能已經更新；重要的屬性以最新快照為準（`ai prepare` 一律用最新的）。

## Verification

- 每筆 AI 屬性都有 `model`、`raw_page_id`、`evidence`。
- 抽查的屬性，依據確實出現在頁面或照片中。
