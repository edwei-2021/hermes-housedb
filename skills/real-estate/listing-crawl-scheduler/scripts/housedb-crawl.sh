#!/usr/bin/env bash
# housedb 定時擷取腳本，給 Hermes cron 的 --no-agent 模式使用。
#
# 安裝：install.sh 會把它複製到 ~/.hermes/scripts/housedb-crawl.sh，
#       並把下方 PYTHON 的預設值換成安裝時的 python3 絕對路徑（排程環境的 PATH 常常很短）。
#
# 和 Hermes 的約定：
#   - 沒有值得通知的變化時不輸出任何文字 → Hermes 不發訊息
#   - 有新刊登、價格變動、下架、解析問題時輸出摘要 → Hermes 原樣轉發到 --deliver 指定的頻道
#   - 結束碼非零 → Hermes 發錯誤警示：3 = 被網站阻擋（已自動冷卻）、4 = 連線錯誤、1 = 解析問題
#
# 可用環境變數覆寫（或直接修改下方預設值）：
#   HOUSEDB_HOME HOUSEDB_PYTHON HOUSEDB_RUN HOUSEDB_MAX_PAGES HOUSEDB_MAX_MINUTES HOUSEDB_REFRESH_DAYS
#   HOUSEDB_DELAY HOUSEDB_NOTIFY（all = 變化與問題都通知；errors = 只通知問題）
#   HOUSEDB_MAX_PHOTOS（每頁最多幾張照片，0 = 不下載）HOUSEDB_SCREENSHOT（1 = 保存全頁截圖，0 = 不保存）
# 這些預設值對應 ~/housedb/TASK.md 第 4、5 節；Hermes 依 TASK.md 同步設定時會修改下方的預設值。
set -uo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
HOUSEDB_HOME="${HOUSEDB_HOME:-$HOME/housedb}"
PYTHON="${HOUSEDB_PYTHON:-python3}"
# run.py 的位置：install.sh --external 會把 repo 裡的路徑寫進下一行的預設值；
# 留空時依序尋找 install.sh 的安裝位置，以及 hermes skills install 沒加 --category 時的位置
RUN="${HOUSEDB_RUN:-}"
if [[ -z "$RUN" ]]; then
  for candidate in \
      "$HERMES_HOME/skills/real-estate/listing-db-pipeline/scripts/run.py" \
      "$HERMES_HOME/skills/listing-db-pipeline/scripts/run.py"; do
    if [[ -f "$candidate" ]]; then RUN="$candidate"; break; fi
  done
fi
if [[ -z "$RUN" || ! -f "$RUN" ]]; then
  echo "housedb：找不到 listing-db-pipeline 的 run.py。請確認 skill 已安裝，或設定 HOUSEDB_RUN=run.py 的完整路徑"
  exit 2
fi

EXTRA=()
[[ "${HOUSEDB_SCREENSHOT:-1}" == "0" ]] && EXTRA+=(--no-screenshot)

exec "$PYTHON" "$RUN" --db "$HOUSEDB_HOME/houses.db" crawl \
  --max-pages "${HOUSEDB_MAX_PAGES:-40}" \
  --max-minutes "${HOUSEDB_MAX_MINUTES:-25}" \
  --refresh-days "${HOUSEDB_REFRESH_DAYS:-7}" \
  --delay "${HOUSEDB_DELAY:-3,6}" \
  --max-photos "${HOUSEDB_MAX_PHOTOS:-40}" \
  --notify "${HOUSEDB_NOTIFY:-all}" \
  --quiet ${EXTRA[@]+"${EXTRA[@]}"}     # 這種寫法相容 macOS 內建的 bash 3.2
