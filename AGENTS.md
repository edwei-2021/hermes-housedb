# housedb repo：開發規則

這份檔案給在這個 repo 裡修改程式或 skill 的 agent 看。
**使用** housedb（擷取、搜尋、排程）的規則在 `workspace/AGENTS.md`，安裝時會複製到 `~/housedb/AGENTS.md`。

## 這個 repo 是什麼

一組 Hermes Agent skills，加上它們呼叫的 Python 程式：把台灣房屋網站（591、信義房屋）的物件頁擷取成 SQLite 資料庫，跨平台去重、搜尋、定時擷取。

```
skills/real-estate/
  listing-db-pipeline/       主流程（擷取、合併、標的物）；所有 Python 程式都在這個 skill 的 scripts/ 裡
  listing-search/            依需求搜尋、儲存的需求
  listing-ai-extract/        從快照、截圖、照片補充屬性
  listing-parser-authoring/  新增或修正平台 parser
  listing-dedup-review/      審核合併
  listing-crawl-scheduler/   定時擷取與 Hermes 排程
workspace/AGENTS.md          使用時的規則（安裝到 ~/housedb/）
workspace/TASK.md            任務說明範本（安裝到 ~/housedb/，由使用者編輯）
tools/validate_skills.py     依 Hermes 規則檢查 SKILL.md
docs/                        給人看的完整說明
install.sh                   安裝腳本
```

程式模組（`skills/real-estate/listing-db-pipeline/scripts/housedb/`）：

| 模組 | 內容 |
|---|---|
| `cli.py` | 所有子指令；每個指令都要支援 `--json` |
| `fetch.py` | Playwright 擷取，產生 snapshot |
| `parsers/` | 每個平台一個模組，用 `@register` 註冊；`base.py` 是共用工具 |
| `normalize.py` | 價格、坪數、樓層、地址、座標的正規化 |
| `match.py` | 合併同一標的物：blocking、計分（含照片證據）、分群 |
| `lifecycle.py` | 主要網址、出售／出租狀態、推定成交、事件 |
| `query.py` | 搜尋（條件、全文、屬性、經緯度）、標的物完整資料、需求 |
| `ai.py` | AI 重新解析：prepare（給 agent 讀）、extract（OpenAI 相容 API） |
| `crawl.py` | 佇列、種子、被擋偵測、冷卻、重試、下架兩段確認 |
| `store.py` | 快照、截圖、照片檔案；照片雜湊 |
| `db.py` | SQLite schema、屬性、全文、空間索引 |

## 修改後一定要跑

```bash
python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests
python3 tools/validate_skills.py skills/real-estate
bash -n install.sh && bash -n skills/real-estate/listing-crawl-scheduler/scripts/housedb-crawl.sh
```

三項都通過才算完成。GitHub Actions（`.github/workflows/ci.yml`）會在每次 push 跑同樣的檢查。
動到 `match.py` 或 `query.py` 時，另外跑 `python3 skills/real-estate/listing-db-pipeline/scripts/benchmark.py 10000 50000`，確認速度與誤併／漏併沒有退化。

## 程式規則

- **相依套件**：Python 標準函式庫，加上 Playwright（擷取，延遲載入）與 Pillow（照片尺寸與感知雜湊，沒有時自動略過）。新增相依套件前先問使用者。
- **CLI 輸出**：所有子指令都要支援 `--json`；結束碼 0 成功、1 部分失敗、2 參數錯誤、3 crawl 被擋、4 crawl 連線錯誤。
- **`crawl --quiet` 沒有值得通知的變化時不能有任何輸出**。Hermes 的 `--no-agent` 排程會把輸出原樣發成通知。
- **時間**一律存 UTC ISO 8601 字串（`crawl.iso()`、`db.now()`）；顯示給使用者時才轉成台北時間。
- **價格**一律存整數「元」。
- **原始資料永不覆寫**：快照、截圖、照片只新增；修正解析一律走 `reparse`。
- **資料表變更**：schema 用 `CREATE ... IF NOT EXISTS`；`schema_meta.version` 記錄版本，改結構時要提供遷移步驟。
- **測試不能連網**：用 `examples/fixtures/` 的 snapshot、`tests/test_crawl.py` 的 `FakeFetcher`，或 Playwright route（`test_fetch_mock.py`、`test_crawl_browser.py`）。
- **跨平台**：程式要能在 Windows 跑（不用 `fcntl`、`signal.SIGKILL` 這類 POSIX 專用功能）。只有 `listing-crawl-scheduler` 宣告 `platforms: [linux, macos]`，因為它的排程腳本是 bash。

## Skill 規則

- `name` 必須和目錄名稱相同，只用小寫英數與連字號。
- `description` 不超過 60 字元（Hermes 的 skill 索引預設只顯示前 60 個字元），觸發條件放最前面，以句號結尾。
- 內文要有 `## When to Use`；建議 24,000 字元以內，細節放 `references/`。
- skill 目錄內不放 `README.md`、`install.sh`、`.env` 這類檔案。
- 指令寫成 `terminal(command="...", timeout=...)`。
- 所有 skill 必須在同一個分類目錄下：其他 skill 用 `${HERMES_SKILL_DIR}/../listing-db-pipeline/scripts/` 引用程式。
- 改變 skill 的行為時，提高 frontmatter 的 `version`，並更新 `CHANGELOG.md`。

## 不要提交的東西

- `houses.db`、`snapshots/`、`exports/`、任何擷取下來的真實資料（`.gitignore` 已排除）
- 經紀人姓名、手機、LINE ID 等個資，包括 fixture 裡的
- 新的 fixture：檔名用 `<平台>_<物件編號>.json`；合成資料用 `synthetic_` 開頭；刪掉 `html` 欄位

## 常見任務

| 任務 | 參考 |
|---|---|
| 新增平台 | `skills/real-estate/listing-parser-authoring/SKILL.md` 流程 B，範本在 `templates/` |
| 調整去重規則 | `skills/real-estate/listing-dedup-review/references/scoring.md` |
| 改資料表 | `db.py` 的 `SCHEMA`，並更新 `listing-db-pipeline/references/schema.md`；只能用 `CREATE ... IF NOT EXISTS` 或額外的遷移步驟，不能讓既有資料庫失效 |
| 改排程行為 | `crawl.py`，並同步更新 `listing-crawl-scheduler` 的 SKILL.md 與 `references/scheduling.md` |
| 改 TASK.md 範本 | `workspace/TASK.md`；章節編號與表格欄位名稱被 skill 引用（`listing-crawl-scheduler` 的同步流程、`listing-db-pipeline` 的條件對照、每日報告 prompt），改名時要一起改 |
