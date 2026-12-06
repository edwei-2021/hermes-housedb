"""591 租屋 SPA 列表分頁展開（rent.591.com.tw/list，SSR HTML）。

租賃端沒有像 bff591 那樣的官方列表 API（PR#11 時確認），沿用共同任務
1127A 已驗證的作法：列表頁 HTML 以卡片切块取 id，必要時依列表上的坪數
做小套房預篩。種子寫法（用 seed add）：

    spa591rent://list?region=1&section=3&kind=2&maxping=12

kind 為 591 列表 kind：2=獨立套房、3=分租套房、8=車位（1127A 口徑）。
maxping 是「建坪上限」預篩：坪數已知且超過才排除，列表未標坪數的保留，
交由詳情頁與報告層做最終口徑（避免列表漏標造成漏件，Ed 11-07 池要件
規則）。5A∪1127A 聯集池：套房類 ≤10 坪，12 留緩衝（Ed 2026-12-06 決定
補齊全覆蓋）。
"""
from __future__ import annotations

import random
import re
import time
import urllib.parse
import urllib.request

LIST_URL = "https://rent.591.com.tw/list"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://rent.591.com.tw/",
    "Accept-Language": "zh-TW,zh;q=0.9",
}
DETAIL_BASE = "https://rent.591.com.tw"
# 單頁卡片少於這個數視為到底（1127A 實測每頁 30 筆）
FULL_PAGE = 5


def params_from_template(url_template: str) -> dict:
    """spa591rent://list?a=1&b=2 → {'a':'1','b':'2'}"""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url_template).query)
    return {k: v[0] for k, v in q.items()}


def parse_list_page(html: str) -> list[dict]:
    """列表頁 HTML → [{'id':..., 'ping': float|None}, ...]（保持頁面順序）。

    卡片以 `<div class="item" data-id="NNNN">` 起頭；廣告卡沒有 data-id，
    自然被跳過。坪數從卡片文字取第一個「N.NN坪」，取不到為 None。
    """
    out = []
    chunks = re.split(r'class="item"\s+data-id="', html or "")
    for ch in chunks[1:]:
        mid = re.match(r"(\d{6,9})", ch)
        if not mid:
            continue
        blob = re.sub(r"<[^>]+>", " ", ch[:6000])
        mg = re.search(r"([\d.]+)\s*坪", blob)
        out.append({"id": mid.group(1),
                    "ping": float(mg.group(1)) if mg else None})
    return out


def fetch_page_html(params: dict, page: int) -> str:
    p = {k: v for k, v in params.items() if k not in ("maxping",)}
    p["page"] = str(page)
    qs = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in sorted(p.items()))
    req = urllib.request.Request(LIST_URL + "?" + qs, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read().decode("utf-8", "replace")


def detail_urls(params: dict, *, gate=None, delay=(2.0, 4.0),
                fetch_page=None, sleep=time.sleep, rng=random.uniform,
                page_limit: int = 150, short_stop: int = 2):
    """分頁取完這個條件的所有掛牌 → (排入的網址數, 詳情頁網址清單)。

    停止條件與 1127A 相同：連續 short_stop 頁卡片數 < FULL_PAGE，或到
    page_limit。gate 傳 RobotsGate；不允許時丟 PermissionError。
    """
    if gate is not None:
        ok, reason = gate.allow(LIST_URL)
        if not ok:
            raise PermissionError(f"robots.txt 不允許 {LIST_URL}：{reason}")
    fetch_page = fetch_page or fetch_page_html
    try:
        maxping = float(params.get("maxping") or 0) or None
    except ValueError:
        maxping = None
    urls, seen = [], set()
    short = 0
    for page in range(1, page_limit + 1):
        try:
            html = fetch_page(params, page)
        except Exception:
            if page == 1:
                raise
            break
        rows = parse_list_page(html)
        if len(rows) < FULL_PAGE:
            short += 1
            if short >= short_stop:
                break
        else:
            short = 0
        for r in rows:
            if maxping is not None and r["ping"] is not None and r["ping"] > maxping:
                continue
            u = f"{DETAIL_BASE}/{r['id']}"
            if u not in seen:
                seen.add(u)
                urls.append(u)
        if page < page_limit:
            sleep(rng(*delay))
    return len(urls), urls
