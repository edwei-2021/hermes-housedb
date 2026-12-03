# snapshot 格式與正規化函式

## snapshot（parser 的輸入）

由 `housedb/fetch.py` 產生，存成資料目錄下 `snapshots/` 的壓縮檔（`raw_page.path`）。

| 鍵 | 型別 | 說明 |
|---|---|---|
| url | str | 物件網址，parser 依此選擇平台 |
| final_url | str | 轉址後的網址；和 url 不同時可能是下架 |
| status | int | HTTP 狀態碼 |
| fetched_at | str | UTC ISO 8601，例如 `2026-12-03T13:00:00+00:00`；屋齡換算建築年的基準 |
| title | str | `document.title` |
| text | str | `document.body.innerText`；標籤與值通常各占一行 |
| meta | dict | `<meta>` 的 name 或 property → content，例如 `og:title`、`description` |
| iframes | list[str] | iframe 的 src；地圖座標常在這裡 |
| links | list[str] | 所有 `<a href>` |
| xhr | list[dict] | 頁面載入時的 JSON 回應：`{"url", "status", "body"}`；單筆上限 2 MB |
| html | str | 渲染後的完整 HTML；`extract_kv` 會從表格與定義清單抽「標籤：值」（fixture 可以刪掉） |
| images | list[str] | 頁面上的照片網址（依順序，已過濾太小的圖） |
| _screenshot | bytes | 全頁截圖；存檔時另存成 JPEG，不在快照 JSON 裡 |
| _images | dict | 渲染時瀏覽器已下載的圖片；存檔時另存到 media/，不在快照 JSON 裡 |

快照存成 `<資料目錄>/snapshots/YYYY/MM/<id>_<sha8>.json.gz`；用 `snapshot 頁面ID --out 檔案` 匯出成一般 JSON。

擷取流程：開頁 → 等 `networkidle`（最多 15 秒）→ 往下捲動觸發 lazy-load → 再等 1.5 秒 → 取值。

## listing dict（parser 的輸出）

| 鍵 | 型別 | 說明 |
|---|---|---|
| source, source_id | str | 平台代號、平台物件編號 |
| url, title | str | |
| listing_type | str | `sale` 或 `rent` |
| price | int | 出售總價或月租，**元** |
| unit_price | int | 單價（元／坪），可為 None |
| deposit | int | 押金（元）；文字型（「二個月」）放 `extra.deposit_text` |
| building_ping, main_ping, balcony_ping, public_ping, land_ping | float | 坪 |
| rooms, halls, baths | int | 房、廳、衛 |
| floor, total_floors | int | 地下樓層為負數；整棟（透天）floor 為 None |
| built_year | int | 建築完成年 |
| building_type | str | 正規化後的型態，見下方 |
| usage, parking | str | 原文 |
| city, district, road | str | 「臺」統一成「台」，不含門牌 |
| coords | list[(lat, lng)] | 所有台灣範圍內的座標候選 |
| agency | str | 仲介公司名稱，不含經紀人個資 |
| extra | dict | 平台特有欄位 |
| kind | str | 標的類型：住宅／土地／店面／辦公／廠房／車位 |
| posted_at | str | 頁面上的刊登或更新日期（ISO 日期）；決定主要網址的「最新刊登」 |
| description | str | 說明文字（meta description） |
| raw_attrs | dict | 頁面上所有「標籤：值」，原樣保存 |

去重最依賴的欄位（`base.KEY_FIELDS`）：price、building_ping、floor、total_floors、rooms、built_year、building_type、road、coords。

## 正規化函式（housedb/normalize.py）

| 函式 | 輸入 → 輸出 |
|---|---|
| `clean(s)` | 全形數字與符號轉半形、去頭尾空白 |
| `to_yuan(s)` | `"2,088萬"` → 20880000；`"1.2億"` → 120000000；`"32,000元/月"` → 32000 |
| `to_ping(s)` | `"26.39坪（主+陽）"` → 26.39；`"87.2㎡"` → 26.38；`"--"` → None |
| `parse_floor(s)` | `"4樓/4樓"`、`"4F/4F"` → (4, 4)；`"B1/12"` → (-1, 12)；`"整棟/3"` → (None, 3) |
| `parse_layout(s)` | `"5房2廳1衛"` → {rooms: 5, halls: 2, baths: 1} |
| `built_year_from_age(age, year)` | (51.0, 2026) → 1975 |
| `normalize_building_type(s)` | 「大樓」→ 電梯大樓、「透天」→ 透天厝、「建地」→ 建地；認不得時回傳 None |
| `classify_kind(型態, 標題, 用途)` | → 住宅／土地／店面／辦公／廠房／車位 |
| `parse_date(s)` | 「2026/11/30」「115年11月30日」→ `2026-11-30` |
| `normalize_address(s)` | `"臺北市中山區合江街"` → {city: 台北市, district: 中山區, road: 合江街} |
| `coords_from_url(url)` | 支援 `q=`、`query=`、`center=`、`ll=`、`@lat,lng`、`!3d…!4d…` |
| `haversine_m(a, b)` | 兩點距離（公尺） |

所有函式無法判讀時回傳 None，不丟例外。

## parser 共用工具（housedb/parsers/base.py）

| 名稱 | 用途 |
|---|---|
| `register(name, match, labels)` | 裝飾器，註冊平台；`labels` 的鍵會檢查是否在 `LABEL_KEYS` |
| `field(text, labels)` | 依序嘗試標籤，回傳第一個命中的值；值是 `--`、`-`、`無資料` 時視為未命中 |
| `field_with_label(text, labels)` | 同上，但回傳 (命中的標籤, 值)，`inspect` 用這個 |
| `fill_common(d, text, labels, snap)` | 依 LABELS 填入共通欄位並收集座標 |
| `collect_coords(snap)` | 從 iframe、連結、XHR JSON 收集座標並去除重複 |
| `empty_listing()` | 所有欄位為 None 的 listing dict |
| `extract_kv(snap)` | 頁面上所有「標籤：值」 |
| `KNOWN_LABELS` | 常見欄位名稱；這些標籤的下一行一律視為值 |
