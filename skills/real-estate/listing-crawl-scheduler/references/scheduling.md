# 排程細節

## Hermes cron 的行為（與本套件相關的部分）

依 Hermes Agent 文件與原始碼（2026-12）：

| 項目 | 行為 |
|---|---|
| 誰執行排程 | Hermes gateway，每 60 秒檢查一次到期的工作。gateway 沒有在跑，排程就不會執行（`hermes gateway install` 安裝成系統服務） |
| `--no-agent --script` | 直接執行腳本，不經過 LLM。腳本必須在 `~/.hermes/scripts/`，參數只寫檔名 |
| 腳本輸出 | stdout 原樣送到 `--deliver` 的頻道；**沒有輸出就不送** |
| 結束碼非零或逾時 | 發錯誤警示 |
| 腳本逾時 | 預設 3600 秒；可用環境變數 `HERMES_CRON_SCRIPT_TIMEOUT` 或 `config.yaml` 的 `cron.script_timeout_seconds` 調整 |
| `.py` 腳本 | 用 Hermes 的 Python 環境執行（通常沒有 Playwright），所以本套件用 `.sh` 包一層 |
| agent 工作 | 每次都是全新 session，`--skill` 可以載入多個 skill |
| 排程中的 agent | 不能再建立新的排程 |
| 時區 | 預設用 `config.yaml` 的 `timezone`；`--timezone Asia/Taipei` 可以單獨指定 |

常用管理指令：`hermes cron list`、`status`、`run <名稱>`、`pause`、`resume`、`edit <名稱> --schedule "every 4h"`、`runs <id>`、`remove`。

## 吞吐量估算

每頁時間 ≈ 渲染（約 3–5 秒）＋ 間隔（3–6 秒）≈ 8–12 秒。

| 設定 | 每批 | 每天 | 1 萬頁需要 |
|---|---|---|---|
| 每 2 小時、40 頁（預設） | 約 6–8 分鐘 | 最多 480 頁 | 約 3 週 |
| 每 1 小時、40 頁 | 約 6–8 分鐘 | 最多 960 頁 | 約 11 天 |
| 每 1 小時、100 頁 | 約 15–20 分鐘 | 最多 2,400 頁 | 約 4–5 天 |

每頁另外會下載照片：優先使用頁面渲染時已載入的圖片，只有延遲載入的照片才額外請求（每張間隔 0.2–0.6 秒）。

另外，抓過 7 天的物件會回頭更新（`--refresh-days`），已收錄 N 筆時每天約有 N/7 頁用在更新。
例如收錄 5,000 筆後，每天約 700 頁用在更新，新物件的速度會變慢；可以把 `HOUSEDB_REFRESH_DAYS` 調成 14。

調整方式：修改 `~/.hermes/scripts/housedb-crawl.sh` 的預設值，或用 `hermes cron edit housedb-crawl --schedule "every 1h"`。
**先用預設值觀察一週**，沒有被擋再逐步加大。網站的阻擋門檻不公開，各平台也不同。

## 儲存空間估算

每個物件頁保存：快照（壓縮後約 0.1–0.5 MB）、全頁截圖（約 0.5–2 MB）、照片（每張約 0.1–0.5 MB，預設最多 40 張）。
粗估每頁 3–15 MB，1 萬個物件約 30–150 GB。相同照片只存一份；同一物件回頭更新時照片通常不會重複存，但每次都會多一份快照和截圖。
**這些是估計值**，第一週請用 `du -sh ~/housedb/{snapshots,screenshots,media}` 實際量測。

降低用量的方式：`HOUSEDB_MAX_PHOTOS=15`、`HOUSEDB_SCREENSHOT=0`、把 `HOUSEDB_REFRESH_DAYS` 調大。

## 只在離峰時段擷取

預設排程是每天 03:00（刻意錯開既有 02:30 的排程任務，決定紀錄 2026-12-04 D）：

```bash
hermes cron edit housedb-crawl --schedule "0 3 * * *"
```

要更密集的話，用 cron 運算式，例如每天 0–7 點每小時一次：

```bash
hermes cron edit housedb-crawl --schedule "15 0-7 * * *"
```

分鐘數不要用 0（上面的 0–7 點範例），避開整點的尖峰。

## 不用 Hermes 的排程

`housedb-crawl.sh` 本身就是一般的 shell 腳本，也可以交給系統排程。這時沒有通知功能，輸出寫到 log 檔。

Linux／macOS（crontab -e）：

```cron
15 */2 * * * $HOME/.hermes/scripts/housedb-crawl.sh >> $HOME/housedb/crawl.log 2>&1
```

Windows（工作排程器，直接呼叫 Python；需要已安裝 Playwright 的 Python）：

```bat
schtasks /create /tn housedb-crawl /sc hourly /mo 2 /tr ^
  "C:\Python312\python.exe C:\Users\me\.hermes\skills\real-estate\listing-db-pipeline\scripts\run.py --db C:\Users\me\housedb\houses.db crawl --quiet"
```

兩種排程不要同時使用；即使同時觸發，鎖檔也會讓第二個直接結束（`status: locked`）。

## 佇列優先順序

| 來源 | 優先權 |
|---|---|
| 使用者用 `queue add` 加入 | 10 |
| 種子展開的列表頁 | 8 |
| 從列表頁發現的物件頁 | 5 |
| 回頭更新的舊物件 | 1 |

同優先權依加入時間排序。`queue add --priority N` 可以自訂。

## 資料表

`crawl_queue`、`crawl_seed`、`crawl_run`、`crawl_state` 的欄位說明見 `listing-db-pipeline` 的 `references/schema.md`。
