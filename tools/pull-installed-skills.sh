#!/usr/bin/env bash
# 把 ~/.hermes/skills/real-estate/ 裡已安裝的 skills 複製回這個 repo，用來保留 agent 在使用中對 skill 的修改。
#
#   bash tools/pull-installed-skills.sh          複製回 repo，然後用 git diff 檢查
#   bash tools/pull-installed-skills.sh --check  只列出有差異的檔案，不複製
#
# 複製後請用 git diff 逐一檢查：要保留的提交，不要的用 git checkout -- <檔案> 還原。
# 只處理 repo 裡已有的 skill；Python 快取檔案會被略過。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
INSTALLED="$HERMES_HOME/skills/real-estate"
CHECK=0
[[ "${1:-}" == "--check" ]] && CHECK=1

if [[ ! -d "$INSTALLED" ]]; then
  echo "找不到 $INSTALLED（用 install.sh --external 安裝時，修改已經直接在 repo 裡，用 git diff 檢查即可）"
  exit 1
fi
if ! git -C "$REPO" diff --quiet -- skills/ 2>/dev/null; then
  echo "repo 的 skills/ 有尚未提交的修改，請先提交或還原，避免混在一起"
  exit 1
fi

changed=0
for dir in "$REPO"/skills/real-estate/*/; do
  name="$(basename "$dir")"
  src="$INSTALLED/$name"
  [[ -d "$src" ]] || { echo "略過 $name：沒有安裝"; continue; }
  diffs="$(diff -rq -x __pycache__ -x .pytest_cache "$dir" "$src" || true)"
  [[ -z "$diffs" ]] && continue
  changed=1
  echo "== $name"
  echo "$diffs" | sed "s|$REPO/||; s|$HERMES_HOME|~/.hermes|g; s|^|   |"
  if [[ $CHECK == 0 ]]; then
    rm -rf "$dir"
    cp -R "$src" "$dir"
    find "$dir" -name __pycache__ -o -name .pytest_cache | xargs rm -rf
  fi
done

if [[ $changed == 0 ]]; then
  echo "已安裝的 skills 和 repo 相同"
elif [[ $CHECK == 0 ]]; then
  echo
  echo "已複製回 repo。接下來："
  echo "  git -C \"$REPO\" diff                     # 逐一檢查"
  echo "  python3 tools/validate_skills.py skills/real-estate"
  echo "  python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests"
fi
