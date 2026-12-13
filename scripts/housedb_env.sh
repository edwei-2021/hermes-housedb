#!/bin/bash
# housedb 排程家族的唯一直譯器來源（Ed 12-12 指示系統性防呆）。
# 動機：裸 python3 依啟動環境 PATH 漂移，曾解析到缺 playwright 的
# ~/.hermes/installs venv → worker 起跑十餘分鐘後才崩、電斷重試死迴圈。
# 規則：候選依序「真的 import 得到 playwright.sync_api」者勝出（可推導、
# 換版不壞），全家 source 本檔，不再各寫各的 python3。
HOUSEDB_PYTHON=""
for c in \
  "$HOME/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3.14" \
  "$HOME/.hermes/tools"/python-3.*/bin/python3.14 \
  "$(command -v python3 || true)"
do
  [ -x "$c" ] || continue
  if "$c" -c "import playwright.sync_api" >/dev/null 2>&1; then
    HOUSEDB_PYTHON="$c"; break
  fi
done
export HOUSEDB_PYTHON

# 起跑閘門：預檢不過 → 非零退出＋告警 TG Home DM（sysops 鏈，12-10 正典）。
# 呼叫端用法：source housedb_env.sh && housedb_preflight || exit 1
housedb_preflight() {
  if [ -z "$HOUSEDB_PYTHON" ]; then
    echo "PREFLIGHT_FAIL: 找不到可 import playwright 的 python（housedb_env.sh 探測全軍覆沒）" >&2
    "$HOME/.local/bin/hermes" send -t "telegram:6492216968" \
      "⚠️ housedb 起跑閘門攔下：無可用 playwright 直譯器，本班不起跑。檢查 ~/.hermes/tools/python-* 依賴。" >/dev/null 2>&1
    return 1
  fi
}
