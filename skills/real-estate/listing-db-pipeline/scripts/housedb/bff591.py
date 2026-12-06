"""591 官方列表 API（BFF）種子：分頁取全量掛牌的詳情頁網址。

Ed 2026-12-04 決定：591 種子從「SPA 列表第一屏」改成官方列表 API 分頁
（作法與參數在共同任務 1127A 已驗證），先把價格帶內的住宅掛牌全量回填，
之後每日展開時只排入新發現的網址，既有物件交給更新輪機制追蹤。

種子網址寫法（用 seed add）：
    bff591://sale/list?regionid=1&section=3&type=2&category=1&price=1500_3500
    regionid 1=台北市；section 為行政區代碼；price「最低_最高」单位萬；
    category=1 為住宅（價格篩選只對住宅有意義）。
    xkind=8 為客戶端過濾：只保留列表 items 中 kind=8（車位）的掛牌；
    這個參數不會送進 API（1127A 車位掃法，Ed 2026-12-06 聯集全覆蓋）。
"""
import json
import random
import time
import urllib.parse
import urllib.request

API = "https://bff-house.591.com.tw/v1/web/sale/list"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://sale.591.com.tw/",
    "Accept": "application/json",
}
DETAIL_BASE = "https://sale.591.com.tw/home/house/detail"


def params_from_template(url_template: str) -> dict:
    """bff591://sale/list?a=1&b=2 → {'a':'1','b':'2'}"""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url_template).query)
    return {k: v[0] for k, v in q.items()}


def fetch_page(params: dict, first_row: int):
    """取單頁 JSON → (總筆數, 物件 list)。"""
    p = dict(params)
    p.setdefault("shType", "list")
    p.setdefault("sort", "1")
    p["firstRow"] = str(first_row)
    qs = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in sorted(p.items()))
    req = urllib.request.Request(API + "?" + qs, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        j = json.loads(resp.read().decode("utf-8", "replace"))
    data = j.get("data") or {}
    return int(data.get("total") or 0), data.get("house_list") or []


def detail_url(item: dict) -> str | None:
    hid = item.get("houseid")
    if not hid:
        return None
    kind = 1 if item.get("is_newhouse") else 2   # 1=新建案 2=中古屋
    return f"{DETAIL_BASE}/{kind}/{hid}.html"


def detail_urls(params: dict, *, gate=None, delay=(2.0, 4.0), max_items: int | None = None,
                sleep=time.sleep, rng=random.uniform, page_limit: int = 400):
    """分頁取完這個條件的所有掛牌 → (591 總筆數, 詳情頁網址清單)。

    gate 傳 RobotsGate；不允許時丟 PermissionError（由排程端記錄、不硬抓）。
    廣告插排（is_pro_advertisement / embed_ad）不列入。
    """
    if gate is not None:
        ok, reason = gate.allow(API)
        if not ok:
            raise PermissionError(f"robots.txt 不允許 {API}：{reason}")
    # xkind 是客戶端過濾參數（例如 8=車位），不送進 API
    kinds = {int(x) for x in str(params.get("xkind") or "").split(",") if x.strip().isdigit()}
    qparams = {k: v for k, v in params.items() if k != "xkind"}
    urls, seen, first, total = [], set(), 0, None
    while (total is None or first < total) and first < page_limit * 40:
        t, items = fetch_page(qparams, first)
        if total is None:
            total = t
        for it in items:
            if it.get("is_pro_advertisement") or it.get("embed_ad"):
                continue
            if kinds and int(it.get("kind") or 0) not in kinds:
                continue
            u = detail_url(it)
            if u and u not in seen:
                seen.add(u)
                urls.append(u)
        if not items:
            break
        first += len(items)
        if max_items and len(urls) >= max_items:
            break
        if first < total:
            sleep(rng(*delay))
    return total or 0, urls
