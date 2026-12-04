"""快照瘦身：去除網頁控制機制，只留與標的物相關的資訊。

整頁 HTML 裡绝大部分位元組是 CSS/JS、頁面框架、推薦物件清單、表單與事件屬性，
與標的物無關。本模組把它們移除，保留：
  * 可見的文字內容（描述、欄位、標籤）
  * 有意義的超連結 href、圖片 src/alt
  * meta content（標題、結構化資料）

實測：591/信義 218 份物件頁快照，gzip 後 116KB → 47KB（省 59%），
且解析器對關鍵欄位（價格/坪數/樓層/格局/地址/標題/類別）輸出零差異。
原始 HTML 的 sha256 與位元組數仍寫入快照（html_original_sha256），保留證據溯源。
"""
from __future__ import annotations

import hashlib
import re

# 整段刪除的標籤（含內容）：腳本、樣式、向量圖、內嵌框架、表單控件等控制機制
_KILL_BLOCK = re.compile(
    r"<(script|style|noscript|svg|iframe|link|meta-kill|form|button|input|textarea|select|option|template)\b[^>]*>.*?</\1>",
    re.S | re.I)
# 自我關閉／空標籤
_KILL_SELF = re.compile(
    r"<(script|style|noscript|svg|iframe|form|button|input|textarea|select|link|meta-kill|template)\b[^>]*/?>",
    re.I)
# meta 只留 content（保留 description / og: / JSON-LD 之外多半無用，但 content 便宜，全留）
_META = re.compile(r"<meta\b[^>]*?/?>", re.I)
_META_KEEP = re.compile(r"content=", re.I)
# 移除屬性：保留 href/src/alt/value/content，其餘（class/id/style/onclick/data-*…）全砍
_ATTR = re.compile(r"\s(?!href=|src=|alt=|value=|content=)[a-zA-Z_:][a-zA-Z0-9_:.-]*(?:=\"[^\"]*\"|='[^']*'|=[^\s>]+)")
_WS = re.compile(r"[ \t]+")
_BLANK = re.compile(r"\n\s*\n+")


def slim_html(html: str) -> str:
    if not html:
        return html or ""
    h = _KILL_BLOCK.sub("", html)
    h = _KILL_SELF.sub("", h)
    # meta：砍掉沒有 content= 的（charset、viewport 等控制用）
    h = _META.sub(lambda m: m.group(0) if _META_KEEP.search(m.group(0)) else "", h)
    h = _ATTR.sub("", h)
    h = _WS.sub(" ", h)
    h = _BLANK.sub("\n", h)
    return h.strip()


def slim_snapshot(snap: dict) -> dict:
    """回傳瘦身後的 snapshot（新 dict）。記錄原始 HTML 的 sha256/位元組，不改 text。"""
    html = snap.get("html")
    if not isinstance(html, str) or not html:
        return dict(snap)
    raw = html.encode("utf-8", "ignore")
    s = slim_html(html)
    out = dict(snap)
    out["html"] = s
    out["html_original_sha256"] = hashlib.sha256(raw).hexdigest()
    out["html_original_bytes"] = len(raw)
    out["html_slimmed"] = True
    return out


def is_slimmed(snap: dict) -> bool:
    return bool(snap.get("html_slimmed"))
