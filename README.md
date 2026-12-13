# housedb：給 Hermes Agent 用的台灣房地產資料庫

把房屋與土地的**出售、出租**頁面完整保存下來（快照、截圖、照片、頁面上所有欄位），讓 Hermes 可以**依你的找房需求搜尋**，
並追蹤每個標的物在哪些頁面刊登、**主要網址**、是否已**推定成交**。

```
銷售頁面 ──► 擷取（快照、截圖、照片）──► 解析（標準欄位＋所有「標籤：值」）──► 合併同一標的物
                                                       ▲                         │
                         AI／人工補充屬性（附依據）─────┘                         ▼
                                    主要網址、推定成交、事件 ──► 依需求搜尋、每日追蹤
```

| 你會得到 | 說明 |
|---|---|
| 同一標的物的所有網址 | 不同平台、不同仲介、出售與出租，全部保留 |
| 主要網址 | 刊登中、最新刊登的頁面；下架時自動換成其他還在刊登的頁面 |
| 推定成交 | 所有頁面都下架時標記「推定已售出／已出租」，附依據；之後又刊登會恢復 |
| 完整資訊 | 原始快照永久保存；頁面上所有欄位都收進來；缺的資訊可以讓 AI 從快照和照片補 |
| 依需求搜尋 | 條件、全文、任意屬性（「管理費<=3000」「車位」）、經緯度範圍；常用需求可以儲存、每天追蹤 |
| 定時擷取 | 分批、被擋自動暫停、下架兩段確認；Hermes 排程通知 |

## 快速開始

```bash
git clone https://github.com/你的帳號/hermes-housedb.git && cd hermes-housedb
bash install.sh
# 編輯 ~/housedb/TASK.md：換成你的條件、列表頁網址、通知頻道
cd ~/housedb && hermes
```

在 Hermes 裡：

```
/listing-db-pipeline 把這兩個物件存起來，看是不是同一間：<網址1> <網址2>
/listing-search 中山區 3 房以上，2,500 萬內，要有平面車位
/listing-crawl-scheduler 依 TASK.md 第一次設定
```

不用網路先試跑：照著 [`examples/walkthrough.md`](skills/real-estate/listing-db-pipeline/examples/walkthrough.md)，5 個銷售頁面 → 3 個標的物 → 搜尋 → 主要網址替換 → 推定成交。

## 六個 skill

| skill | 什麼時候用 |
|---|---|
| `listing-db-pipeline` | 給網址、擷取入庫、看某個標的物 |
| `listing-search` | 描述找房找地的需求、搜尋、追蹤新物件 |
| `listing-ai-extract` | 需要資料庫沒有的欄位（從快照、截圖、照片判斷） |
| `listing-crawl-scheduler` | 定時或大量擷取、處理擷取通知 |
| `listing-dedup-review` | 確認「是不是同一個標的物」 |
| `listing-parser-authoring` | 新增網站、修正欄位 |

## 文件

| 給誰 | 文件 | 內容 |
|---|---|---|
| 你 | [`docs/user-guide.md`](docs/user-guide.md) | **完整使用說明** |
| 你 | [`docs/github.md`](docs/github.md) | **GitHub 程序**：建立 repo、安裝、更新、保留 agent 對 skill 的修改 |
| 你與 Hermes | [`workspace/TASK.md`](workspace/TASK.md) | **任務設定**（由你編輯），安裝到 `~/housedb/TASK.md` |
| 你與 Hermes | [`examples/walkthrough.md`](skills/real-estate/listing-db-pipeline/examples/walkthrough.md) | 逐步範例與實際輸出 |
| Hermes（使用時） | [`workspace/AGENTS.md`](workspace/AGENTS.md) | 安裝到 `~/housedb/AGENTS.md`：觀念、用哪個 skill、規則、回報格式 |
| Hermes（使用時） | `skills/real-estate/*/SKILL.md` | 各 skill 的指令、流程、陷阱 |
| Hermes（開發時） | [`AGENTS.md`](AGENTS.md) | 修改程式或 skill 的規則 |
| 所有人 | [`CHANGELOG.md`](CHANGELOG.md) | 版本紀錄 |

## 狀態與限制

- 188 個測試（含真實 Chromium 整合測試，網頁為模擬）；CI 在每次 push 時執行
- **實價登錄層**（`txn` 指令）：內政部成交／租賃登記以 `txn_record` 表入庫同資料庫，
  自然鍵＝案號、整列原文保存；支援半徑查詢與「成交↔下架掛牌」配對旗標
- **尚未對 591、信義的真實網站執行過擷取**，也尚未在實際的 Hermes 環境安裝；第一次使用請依 `listing-parser-authoring` 用真實頁面核對
- 儲存空間粗估每個物件頁 3–15 MB（照片為主），請實際量測
- 請遵守各網站的 robots.txt 與服務條款；程式預設每頁間隔 3–6 秒，被擋時自動暫停

## 授權

MIT，見 [`LICENSE`](LICENSE)。
