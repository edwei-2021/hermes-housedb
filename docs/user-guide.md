# housedb 使用說明（第 2 版）

台灣房地產（房屋與土地、出售與出租）資料庫：**資訊完整保存**、**依找房需求搜尋**、追蹤每個標的物在哪些頁面刊登、主要網址、是否已推定成交。
總覽見 `README.md`；GitHub 相關程序見 `docs/github.md`。

## 目次

- [1. 這套系統做什麼](#1-這套系統做什麼)
- [2. 目錄結構](#2-目錄結構)
- [3. Hermes 會讀哪些檔案](#3-hermes-會讀哪些檔案)
- [4. 安裝](#4-安裝)
- [5. 任務說明 TASK.md](#5-任務說明-taskmd)
- [6. 在 Hermes 裡使用](#6-在-hermes-裡使用)
- [7. 命令列](#7-命令列)
- [8. 定時擷取](#8-定時擷取)
- [9. 儲存空間與規模](#9-儲存空間與規模)
- [10. agent 怎麼從使用中學習](#10-agent-怎麼從使用中學習)
- [11. 修改之後](#11-修改之後)
- [12. 驗證狀況與限制](#12-驗證狀況與限制)

---

## 1. 這套系統做什麼

### 1.1 標的物與銷售頁面

| 名詞 | 說明 |
|---|---|
| 銷售頁面 | 某平台上的一筆刊登（一個網址），出售或出租 |
| 標的物 | 實體的房屋或土地；同一個標的物可以有多個銷售頁面，**全部網址都保留** |
| 主要網址 | 仍在刊登中的頁面裡**最新刊登**的一個；有出售頁面時以出售為準 |
| 推定已售出／已出租 | 所有出售（出租）頁面都下架；下架也可能是撤銷委託，所以是「推定」 |

頁面下架時：同一標的物還有其他頁面在刊登 → **換主要網址**；全部下架 → **推定成交**；之後又出現刊登 → **重新上架**。每個變化都記成事件。

### 1.2 資訊完整保存

| 層 | 內容 | 用途 |
|---|---|---|
| 原始資料 | 頁面快照（HTML、文字、XHR JSON）、全頁截圖、照片 | 永久保存；解析規則改了可以重新解析；AI 可以重讀 |
| 解析結果 | 標準欄位（價格、坪數、樓層……）＋頁面上**所有**「標籤：值」 | 合併、搜尋 |
| 彈性屬性 | parser、AI、人工補充的任何欄位，附來源、模型、信心、原文依據 | 搜尋原本沒有欄位的條件 |

### 1.3 依需求搜尋

條件（地區、價格、坪數、房數、型態、樓層、屋齡、類型、狀態）、全文關鍵字、任意屬性（「管理費<=3000」「車位」）、經緯度範圍、網址。
欄位不夠時，Hermes 讀候選物件的快照與照片判斷，並把結果寫成屬性，下次就能直接搜尋。常用的需求可以儲存起來，每天追蹤新物件。

---

## 2. 目錄結構

```
hermes-housedb/
├── README.md                       總覽與文件索引
├── AGENTS.md                       開發規則：給在 repo 裡修改程式的 agent
├── CHANGELOG.md / LICENSE / .gitignore / .github/workflows/ci.yml
├── install.sh                      安裝腳本（--external、--no-browser）
├── docs/
│   ├── user-guide.md               本文件
│   └── github.md                   GitHub repository 程序
├── workspace/
│   ├── AGENTS.md                   使用規則：安裝到 ~/housedb/
│   └── TASK.md                     任務說明範本：安裝到 ~/housedb/，由你編輯
├── tools/
│   ├── validate_skills.py          依 Hermes 規則檢查 SKILL.md
│   └── pull-installed-skills.sh    把 agent 修改過的 skill 帶回 repo
└── skills/real-estate/
    ├── listing-db-pipeline/        ★ 主流程：擷取、合併、標的物
    │   ├── SKILL.md
    │   ├── references/schema.md    資料與檔案結構、效能
    │   ├── examples/walkthrough.md 完整範例（含主要網址替換與推定成交）
    │   ├── examples/fixtures/      5 個範例快照
    │   └── scripts/                ← 所有程式
    │       ├── run.py              入口
    │       ├── benchmark.py        效能與正確率測試
    │       ├── housedb/            cli、fetch、parsers/、normalize、match、lifecycle、query、ai、crawl、store、db
    │       └── tests/              81 個測試
    ├── listing-search/             依需求搜尋、儲存的需求
    ├── listing-ai-extract/         從快照、截圖、照片補充屬性
    ├── listing-dedup-review/       審核合併（含 references/scoring.md、review-guidelines.md）
    ├── listing-parser-authoring/   新增或修正平台（含範本與 snapshot 格式）
    └── listing-crawl-scheduler/    定時擷取（排程腳本、每日報告 prompt、排程細節）
```

六個 skill 共用 `listing-db-pipeline/scripts/` 的程式（用 `${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/` 引用），**必須放在同一個分類資料夾下**。

| skill | 什麼時候用 |
|---|---|
| `listing-db-pipeline` | 給網址、擷取入庫、看某個標的物 |
| `listing-search` | 描述找房找地的需求、搜尋、追蹤新物件 |
| `listing-ai-extract` | 需要資料庫沒有的欄位（車位、廁所開窗、使用分區……） |
| `listing-crawl-scheduler` | 定時或大量擷取、處理擷取通知 |
| `listing-dedup-review` | 確認「是不是同一個標的物」 |
| `listing-parser-authoring` | 新增網站、修正欄位 |

---

## 3. Hermes 會讀哪些檔案

| 檔案 | 什麼時候讀 | 內容 |
|---|---|---|
| `~/housedb/AGENTS.md` | 在 `~/housedb/` 啟動 `hermes` 時自動載入 | 用哪個 skill、觀念、規則、回報格式 |
| `~/housedb/TASK.md` | AGENTS.md 要求每次工作前讀；每日報告排程也會讀 | 你的條件、來源、節奏、通知、報告格式、權限 |
| 6 個 SKILL.md 的名稱與說明 | 每次對話的 skill 索引 | 判斷要載入哪個 skill |
| SKILL.md 內文 | 需要時，或你輸入 `/skill名稱` | 指令、流程、陷阱、完成條件 |
| `references/`、`examples/`、`templates/` | SKILL.md 指示時 | 細節 |
| repo 根目錄的 `AGENTS.md` | 在 repo 裡啟動 `hermes` 時 | 開發規則 |

---

## 4. 安裝

需求：Python 3.10 以上、Hermes Agent、git。

| 方式 | skills 位置 | 適合 |
|---|---|---|
| A. `bash install.sh` | 複製到 `~/.hermes/skills/real-estate/` | 一般使用（建議） |
| B. `bash install.sh --external` | 留在 repo，由 `external_dirs` 引用 | 會修改 skill、想用 git 管理 agent 的修改 |
| C. `hermes skills install` | Skills Hub 從 GitHub 下載 | 不 clone repo；要手動補做幾個步驟 |

方法 A 會：複製 skills（已存在的先備份到 `~/.hermes/skill-backups/`）→ 安裝 Playwright、Pillow、Chromium → 安裝排程腳本到 `~/.hermes/scripts/`
→ 建立 `~/housedb/` 並放入 `AGENTS.md`、`TASK.md`（已存在時不覆蓋）→ 跑測試。重複執行是安全的。

方法 B、C 的細節見 `docs/github.md` 第 5 節。方法 C 一定要加 `--category real-estate`。

---

## 5. 任務說明 TASK.md

`~/housedb/TASK.md` 是你寫給 Hermes 的設定：目標、關注條件、資料來源、擷取節奏（含照片、截圖、儲存上限）、通知、每日報告格式、權限。

- 只改標示 ✏️ 的內容，標題和表格欄位名稱不要改。
- 第 2、6、7、8 節下次工作時生效；第 2 節會存成需求「我的條件」。
- 改了第 3、4、5 節，在 Hermes 裡說「依 TASK.md 同步設定」，Hermes 列出差異、你確認後才套用。
- 第一次使用：`/listing-crawl-scheduler 依 TASK.md 第一次設定`。

---

## 6. 在 Hermes 裡使用

在工作目錄啟動：`cd ~/housedb && hermes`。

```
/listing-db-pipeline 把這兩個物件存起來，看是不是同一間：<網址1> <網址2>
/listing-search 中山區、松山區 3 房以上，2,500 萬內，要有平面車位，廁所要開窗
/listing-search 我之前看的這間還在賣嗎？ <網址>
/listing-search 松山區的建地，臨路 8 米以上，每天告訴我有沒有新的
/listing-ai-extract 把標的物 12 的照片看一下，確認主臥有沒有對外窗
/listing-crawl-scheduler 依 TASK.md 第一次設定
```

不指定 skill 也可以，Hermes 會依說明自動挑選。

---

## 7. 命令列

不透過 Hermes 也可以直接用：`python3 ~/.hermes/skills/real-estate/listing-db-pipeline/scripts/run.py --db ~/housedb/houses.db <指令>`。
所有指令都支援 `--json`。結束碼：0 成功、1 部分失敗、2 參數錯誤、3 crawl 被擋、4 crawl 連線錯誤。

### 7.1 資料

| 指令 | 用途 |
|---|---|
| `fetch URL... [--no-photos] [--no-screenshot] [--no-dedupe]` | 擷取、保存快照／截圖／照片、解析、入庫、合併 |
| `ingest FILE...` | 匯入已存的快照 JSON |
| `inspect FILE` | 只解析不入庫：標籤命中、所有「標籤：值」、缺的欄位 |
| `reparse` | 解析規則修改後，從快照重新解析全部資料 |
| `snapshot 頁面ID --out FILE`、`snapshot --raw-page ID --out FILE` | 匯出快照 |

### 7.2 標的物

| 指令 | 用途 |
|---|---|
| `dedupe` | 合併同一標的物，重算主要網址與狀態 |
| `show 標的物ID` | 完整資料：所有網址、價格歷史、屬性與來源、照片、截圖、事件 |
| `events [--property ID] [--hours H] [--type T]` | 事件 |
| `gone 頁面ID [--reason R] [--undo]` | 手動標記下架（例如已知成交）或取消 |
| `review`、`label A B same/different --note 理由`、`decisions` | 審核合併 |
| `report [--csv FILE]` | 全部列出或匯出 |

### 7.3 搜尋

```bash
run.py search --district 中山區 --listing-type sale --max-price 2500 --min-rooms 3 --sort unit_price
run.py search --attr "管理費<=3000" --attr 車位 --text "廁所開窗"
run.py search --kind 土地 --attr "臨路寬>=8" --district 松山區
run.py search --near 25.0587,121.5397 --radius 300
run.py search --url https://www.sinyi.com.tw/buy/house/6128CP
run.py search --status presumed_sold --road 合江
```

| 參數 | 說明 |
|---|---|
| `--city`、`--district`、`--road` | 地區；路段部分比對 |
| `--near 緯度,經度`、`--near-property ID`、`--radius` | 範圍（預設 500 公尺） |
| `--kind`、`--type` | 類型（住宅／土地／店面……）、型態（電梯大樓、建地……） |
| `--listing-type`、`--min-price`、`--max-price` | 出售價格沒寫單位視為萬；租金為元 |
| `--min-ping`、`--max-ping`、`--min-rooms`、`--max-rooms`、`--floor`、`--built-after` | 房屋條件；土地的坪數是地坪 |
| `--status` | `on_market`（預設）、`presumed_sold`、`presumed_rented`、`any` |
| `--text` | 全文，每個詞都要出現（3 字以上用索引；2 字用 LIKE） |
| `--attr` | 屬性：`鍵`（存在）、`鍵=文字`、`鍵>=數字`、`鍵<=數字`、`鍵!=文字` |
| `--multi-listing`、`--sort`、`--limit` | 多頁面、排序、數量 |

### 7.4 需求、屬性、AI

| 指令 | 用途 |
|---|---|
| `need add 名稱 <search 參數> --note 原始需求` | 儲存需求 |
| `need run 名稱 [--since-hours 24]`、`need list`、`need delete 名稱` | 執行（標出新物件）、列出、刪除 |
| `attr list 頁面ID`、`attr list --property ID` | 查看屬性 |
| `attr set 頁面ID 鍵 值 [--source manual/ai] [--model] [--evidence] [--confidence] [--raw-page]` | 補充屬性 |
| `ai prepare 頁面ID [--fields 車位,廁所開窗]` | 給 Hermes 讀的解析資料（頁面文字、截圖、照片路徑） |
| `ai extract --listing ID / --property ID / --missing 鍵 [--fields] [--limit] [--yes]` | 呼叫 OpenAI 相容 API 批次解析（環境變數 `HOUSEDB_LLM_BASE_URL`、`HOUSEDB_LLM_MODEL`、`HOUSEDB_LLM_API_KEY`） |

### 7.5 定時擷取

`queue add|status|retry-failed|clear-cooldown`、`seed add|list|enable|disable`、`crawl`、`changes`，見第 8 節。

---

## 8. 定時擷取

```
 使用者：queue add 網址 / seed add 列表頁
                 ▼
 crawl_queue ──► crawl（每日 03:00，最多 40 頁、25 分鐘）──► 快照＋截圖＋照片 ──► 解析入庫 ──► 合併
    ▲                 │
    │                 ├─ 列表頁 → 找出物件連結 → 加回佇列
    │                 ├─ 被擋 → 停止，冷卻 2／6／24 小時
    │                 ├─ 逾時、空白頁 → 1／2／4 小時後重試
    │                 └─ 404、轉址、已下架 → 疑似下架 → 6 小時後再確認 → 下架 → 換主要網址或推定成交
    └── 抓過 7 天的物件回頭更新價格與狀態
```

在 Hermes 裡設定：`/listing-crawl-scheduler 依 TASK.md 第一次設定`。會建立兩個排程：

| 排程 | 內容 | LLM |
|---|---|---|
| `housedb-crawl` | 每天 03:00 執行 `~/.hermes/scripts/housedb-crawl.sh`（刻意錯開既有 02:30 的排程任務，避免同時段搶資源；決定紀錄 2026-12-04 D） | 不用（`--no-agent`） |
| `housedb-daily` | 每天整理變化、執行儲存的需求、處理待審核配對 | 用 |

`housedb-crawl` 利用 Hermes `--no-agent` 的規則：沒有輸出就不通知；有新刊登、價格變動、主要網址替換、推定成交時輸出摘要；被擋或解析錯誤時結束碼非零，發出警示。
細節（指令、吞吐量、儲存估算、系統排程替代方案）見 `listing-crawl-scheduler/references/scheduling.md`。

---

## 9. 儲存空間與規模

| 項目 | 估計 |
|---|---|
| 每個物件頁 | 快照 0.1–0.5 MB、截圖 0.5–2 MB、照片每張 0.1–0.5 MB（預設最多 40 張）；粗估 3–15 MB |
| 1 萬個物件 | 約 30–150 GB（相同照片只存一份） |
| 擷取速度 | 每頁約 8–12 秒；預設每天最多約 480 頁 |

以上是估計值，請在第一週用 `du -sh ~/housedb/{snapshots,screenshots,media}` 實際量測。降低用量：`--max-photos`、`--no-screenshot`、拉長更新週期。

資料庫本身（模擬資料，不含檔案）：

| 銷售頁面 | 合併 | 半徑搜尋 | 條件搜尋 | 資料庫 | 記憶體峰值 |
|---|---|---|---|---|---|
| 10,000 | 1.1 秒 | 0.5 ms | 3.3 ms | 12 MB | 78 MB |
| 100,000 | 18.6 秒 | 2.3 ms | 27.8 ms | 127 MB | 518 MB |

---

## 10. agent 怎麼從使用中學習

| 累積什麼 | 存在哪裡 | 誰會用 |
|---|---|---|
| 平台改版、失敗模式 | 各 SKILL.md 的 Pitfalls | 之後遇到同類問題的 agent |
| 合併判定與理由 | `match_decision`（`--note`） | 調整合併規則 |
| AI 或人工找到的欄位 | `listing_attr`（附依據） | 下次直接用 `--attr` 搜尋 |
| 常用的找房需求 | `need` | 每日報告、重複搜尋 |
| 真實頁面樣本 | `examples/fixtures/` ＋ 測試 | 修 parser 時防止退化 |
| 原始快照、截圖、照片 | 資料目錄 | 解析規則改了以後重新解析；AI 重新閱讀 |

把 agent 對 skill 的修改帶回 repo：`docs/github.md` 第 7 節。

---

## 11. 修改之後

```bash
python3 tools/validate_skills.py skills/real-estate
python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests
```

push 到 GitHub 時 CI 也會自動執行。修改程式的規則見根目錄 `AGENTS.md`。

`validate_skills.py` 依 Hermes 原始碼的規則檢查：frontmatter 格式、名稱與目錄一致、description 在 Hermes 索引顯示的 60 字元以內、要有 `When to Use`、引用的檔案存在。

---

## 12. 驗證狀況與限制

已驗證：

- 81 個測試全部通過，包括：主要網址的選擇與替換、推定已售出／已出租、重新上架、事件跟著合併搬移、下架兩段確認、
  「標籤：值」通用抽取、土地類型判斷與合併、住宅與土地不互相合併、照片保存去重與作為合併證據、全文與屬性搜尋、
  AI 解析（本機模擬的 OpenAI 相容 API）、需求、完整資料、從快照檔重新解析
- 真實 Chromium 整合測試（網頁為模擬）：列表頁 → 發現物件 → 擷取 → 快照、截圖、照片（使用渲染時已載入的圖片）→ 合併 → 疑似下架
- 依 Hermes 規則檢查 6 個 SKILL.md
- 效能：10 萬筆模擬資料

尚未驗證：

- **沒有對 591、信義的真實網站執行過擷取**；欄位標籤、列表頁連結、照片網址、阻擋與下架頁面都要用真實網站核對
- **沒有在真正的 Hermes 裡安裝 skill、建立排程**
- AI 解析只用模擬的 API 測過；實際模型的抽取品質要抽查
- 儲存空間是估計值
- 推定成交的準確度取決於下架判斷；網站改版造成大量轉址時可能誤判（有兩段確認，仍需注意）
