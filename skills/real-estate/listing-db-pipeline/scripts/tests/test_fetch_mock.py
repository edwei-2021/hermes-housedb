"""fetch.py 的整合測試：不連外網，用 Playwright route 攔截請求、回傳模擬頁面。

模擬 591 的行為：HTML 一開始只有 ${price} 模板，載入後由 JS 呼叫 /api/detail
取得價格與座標再填入。驗證 fetch 會等 JS 跑完、並把 XHR JSON 存進 snapshot。
沒有安裝 Playwright 或 Chromium 時自動略過。
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pw = pytest.importorskip("playwright.sync_api")

URL = "https://sale.591.com.tw/home/house/detail/2/12345678.html"

HTML = """<!doctype html><html><head>
<meta property="og:title" content="模擬物件-測試房屋測試店">
<meta name="description" content="模擬物件，售價1888萬，建坪30.5坪，台北市大安區和平東路二段">
</head><body>
<div>總價</div><div id="price">${price}</div>
<div>樓層</div><div id="floor">${floor}</div>
<div>型態</div><div>電梯大樓</div>
<script>
fetch('/api/detail?id=12345678').then(r => r.json()).then(j => {
  setTimeout(() => {
    document.getElementById('price').textContent = j.data.price;
    document.getElementById('floor').textContent = j.data.floor;
  }, 300);
});
</script></body></html>"""

API = {"data": {"price": "1,888萬", "floor": "7F/12F",
                "position": {"lat": 25.0263, "lng": 121.5434}}}


def _handler(route):
    url = route.request.url
    if url.startswith(URL):
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML)
    elif "/api/detail" in url:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(API))
    else:
        route.fulfill(status=204, body="")


def test_fetch_waits_for_js_and_captures_xhr():
    from housedb import parsers
    from housedb.fetch import fetch_one
    try:
        with pw.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(locale="zh-TW")
            ctx.route("**/*", _handler)
            snap = fetch_one(ctx, URL, 20_000)
            browser.close()
    except Exception as e:  # 環境沒有 Chromium
        pytest.skip(f"Chromium 無法啟動：{e}")

    assert "${price}" not in snap["text"]
    assert any("/api/detail" in x["url"] for x in snap["xhr"])
    d = parsers.parse(snap)
    assert "1,888萬" in snap["text"]                 # 價格來自 JS 渲染，不是 meta 備援
    assert d["price"] == 18_880_000
    assert (d["floor"], d["total_floors"]) == (7, 12)
    assert d["coords"] == [(25.0263, 121.5434)]        # 由 XHR JSON 取得
    assert d["road"] == "和平東路二段"                  # 由 meta description 取得
    assert d["building_type"] == "電梯大樓"
