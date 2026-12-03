#!/usr/bin/env bash
# 安裝 housedb 的 Hermes skills、Python 套件、排程腳本，並建立工作目錄。
#
#   bash install.sh                 複製 skills 到 ~/.hermes/skills/real-estate/（建議）
#   bash install.sh --external      不複製 skills；由 ~/.hermes/config.yaml 的 external_dirs 直接引用這個 repo
#   bash install.sh --no-browser    不安裝 Chromium（只處理已存的 snapshot 時）
#
# 環境變數：
#   HERMES_HOME    Hermes 設定目錄，預設 ~/.hermes
#   HOUSEDB_HOME   工作目錄，預設 ~/housedb
#
# 重複執行是安全的：已存在的 skill 會先備份到 ~/.hermes/skill-backups/，
# 已存在的 ~/housedb/AGENTS.md、~/housedb/TASK.md 不會被覆蓋。
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
HOUSEDB_HOME="${HOUSEDB_HOME:-$HOME/housedb}"
INSTALL_BROWSER=1
EXTERNAL=0
for arg in "$@"; do
  case "$arg" in
    --no-browser) INSTALL_BROWSER=0 ;;
    --external)   EXTERNAL=1 ;;
    -h|--help)    sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "未知的選項：$arg（可用 --external、--no-browser）"; exit 2 ;;
  esac
done

LOCAL_CHANGES=""
if [[ $EXTERNAL == 1 ]]; then
  SKILLS_ROOT="$SRC/skills/real-estate"
  echo "==> external 模式：skills 留在 $SKILLS_ROOT，不複製"
else
  SKILLS_ROOT="$HERMES_HOME/skills/real-estate"
  echo "==> 安裝 skills 到 $SKILLS_ROOT"
  mkdir -p "$SKILLS_ROOT"
  for skill in "$SRC"/skills/real-estate/*/; do
    name="$(basename "$skill")"
    if [[ -d "$SKILLS_ROOT/$name" ]]; then
      if ! diff -rq -x __pycache__ -x .pytest_cache "$skill" "$SKILLS_ROOT/$name" >/dev/null 2>&1; then
        LOCAL_CHANGES="${LOCAL_CHANGES:-} $name"
      fi
      # 備份放在 skills/ 之外，否則 Hermes 會把備份當成另一個同名 skill 載入
      backup="$HERMES_HOME/skill-backups/real-estate/$name.$(date +%Y%m%d%H%M%S)"
      mkdir -p "$(dirname "$backup")"
      echo "    $name 已存在，備份到 $backup"
      mv "$SKILLS_ROOT/$name" "$backup"
    fi
    cp -R "$skill" "$SKILLS_ROOT/$name"
    echo "    已安裝 $name"
  done
fi
PIPELINE="$SKILLS_ROOT/listing-db-pipeline"

echo "==> 安裝 Python 套件"
python3 -m pip install -q -r "$PIPELINE/scripts/requirements.txt" \
  || python3 -m pip install -q --user -r "$PIPELINE/scripts/requirements.txt"

if [[ $INSTALL_BROWSER == 1 ]]; then
  echo "==> 安裝 Chromium（fetch 與 crawl 需要）"
  python3 -m playwright install chromium
fi

echo "==> 安裝排程腳本到 $HERMES_HOME/scripts/"
mkdir -p "$HERMES_HOME/scripts"
PY_ABS="$(command -v python3)"
RUN_DEFAULT=""
[[ $EXTERNAL == 1 ]] && RUN_DEFAULT="$PIPELINE/scripts/run.py"
TARGET="$HERMES_HOME/scripts/housedb-crawl.sh"
[[ -f "$TARGET" ]] && cp "$TARGET" "$TARGET.bak.$(date +%Y%m%d%H%M%S)"
# 排程環境的 PATH 常常很短：寫入 python3 的絕對路徑；external 模式另外寫入 run.py 的位置
sed -e "s|PYTHON=\"\${HOUSEDB_PYTHON:-python3}\"|PYTHON=\"\${HOUSEDB_PYTHON:-$PY_ABS}\"|" \
    -e "s|RUN=\"\${HOUSEDB_RUN:-}\"|RUN=\"\${HOUSEDB_RUN:-$RUN_DEFAULT}\"|" \
    "$SRC/skills/real-estate/listing-crawl-scheduler/scripts/housedb-crawl.sh" > "$TARGET"
chmod +x "$TARGET"
echo "    $TARGET（Python：$PY_ABS）"

echo "==> 建立工作目錄 $HOUSEDB_HOME"
mkdir -p "$HOUSEDB_HOME/snapshots" "$HOUSEDB_HOME/exports"
if [[ -f "$HOUSEDB_HOME/AGENTS.md" ]]; then
  if ! cmp -s "$SRC/workspace/AGENTS.md" "$HOUSEDB_HOME/AGENTS.md"; then
    echo "    AGENTS.md 已存在且內容不同，保留原檔（新版本：$SRC/workspace/AGENTS.md）"
  fi
else
  cp "$SRC/workspace/AGENTS.md" "$HOUSEDB_HOME/AGENTS.md"
fi
# TASK.md 是使用者自己編輯的任務說明：只在第一次安裝時放入範本，之後絕不覆蓋
if [[ -f "$HOUSEDB_HOME/TASK.md" ]]; then
  echo "    TASK.md 已存在，保留你的版本"
else
  cp "$SRC/workspace/TASK.md" "$HOUSEDB_HOME/TASK.md"
  NEW_TASK=1
fi

echo "==> 執行測試"
python3 -m pytest -q "$PIPELINE/scripts/tests"

if [[ $EXTERNAL == 1 ]]; then
  cat <<MSG

還差一步：在 $HERMES_HOME/config.yaml 加入（已有 skills: 區塊時，只加 external_dirs 那兩行）：

skills:
  external_dirs:
    - $SRC/skills
MSG
fi

if [[ -n "$LOCAL_CHANGES" ]]; then
  cat <<MSG

注意：這些 skill 安裝前和 repo 版本不同（可能是 agent 在使用中修改的）：$LOCAL_CHANGES
舊版本已備份在 $HERMES_HOME/skill-backups/real-estate/。要保留那些修改，請把備份比對後合併回 repo，
下次更新前可以先執行 tools/pull-installed-skills.sh。
MSG
fi

if [[ "${NEW_TASK:-0}" == 1 ]]; then
  cat <<MSG

請先編輯任務說明：$HOUSEDB_HOME/TASK.md
（目前是範例值；把關注條件、列表頁網址、通知頻道換成你自己的）
MSG
fi

cat <<MSG

完成。接下來：
  cd $HOUSEDB_HOME && hermes
  然後輸入：/listing-db-pipeline 幫我整理這兩個物件 <網址1> <網址2>

編輯好 TASK.md 之後，要開始定時擷取時，在 Hermes 裡輸入：
  /listing-crawl-scheduler 依 TASK.md 第一次設定
（排程需要 Hermes gateway 常駐：hermes gateway install）
MSG
