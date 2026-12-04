"""crawl 的瀏覽器整合測試：真的 Chromium，不連外網（Playwright route 回傳模擬頁面）。

模擬：
  - 列表頁：物件連結由 JS 在載入後插入（和多數房屋網站一樣是前端渲染）
  - 兩個物件頁：內容取自 examples/fixtures
  - 一個已下架的物件：回傳 404
沒有 Playwright 或 Chromium 時自動略過。
"""
import html
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pw = pytest.importorskip("playwright.sync_api")
pytest.importorskip("PIL")

from housedb import crawl, db  # noqa: E402
from housedb.fetch import BrowserFetcher  # noqa: E402
from housedb.robots import RobotsGate  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"
LIST = "https://www.sinyi.com.tw/buy/list/test-zone/1"
SINYI = "https://www.sinyi.com.tw/buy/house/6128CP"
S591 = "https://sale.591.com.tw/home/house/detail/2/20810925.html"
GONE = "https://www.sinyi.com.tw/buy/house/9999ZZ"

LIST_HTML = f"""<!doctype html><html><head><title>中山區買屋</title></head><body>
<div id="list">載入中…</div>
<script>
setTimeout(() => {{
  document.getElementById('list').innerHTML =
    '<a href="{SINYI}?from=list">公園首排美寓</a><br>' +
    '<a href="{S591}">台北大學收租5房</a><br>' +
    '<a href="{GONE}">已售物件</a><br>' +
    '<a href="https://www.sinyi.com.tw/about">關於我們</a>';
}}, 400);
</script></body></html>"""


def _jpeg(seed):
    import io
    from PIL import Image, ImageDraw
    import random
    # 加入雜訊，讓檔案大小接近真實照片（低於 15 KB 的圖會被當成圖示過濾掉）
    img = Image.frombytes("RGB", (800, 600), random.Random(seed).randbytes(800 * 600 * 3))
    ImageDraw.Draw(img).ellipse([seed * 40, 50, seed * 40 + 300, 400], fill=(seed * 60 % 255, 120, 90))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


PHOTOS = {f"https://img.example.com/p{i}.jpg": _jpeg(i) for i in (1, 2)}
ICON = "https://img.example.com/logo.png"


def detail_html(name):
    snap = json.loads((FIX / name).read_text(encoding="utf-8"))
    metas = "".join(f'<meta {"property" if k.startswith("og:") else "name"}="{k}" content="{html.escape(v)}">'
                    for k, v in snap.get("meta", {}).items())
    body = "".join(f"<div>{html.escape(line)}</div>" for line in snap["text"].split("\n"))
    links = "".join(f'<a href="{html.escape(u)}">地圖</a>' for u in snap.get("links", []))
    frames = "".join(f'<iframe src="{html.escape(u)}"></iframe>' for u in snap.get("iframes", []))
    imgs = "".join(f'<img src="{u}" width="800" height="600">' for u in PHOTOS) + f'<img src="{ICON}">'
    return f"<!doctype html><html><head>{metas}</head><body>{body}{links}{frames}{imgs}</body></html>"


PAGES = {LIST: LIST_HTML, SINYI: detail_html("sinyi_6128CP.json"), S591: detail_html("591_20810925.json")}


class RoutedFetcher(BrowserFetcher):
    def __enter__(self):
        super().__enter__()

        def handler(route):
            url = route.request.url
            if route.request.resource_type == "document" and url in PAGES:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGES[url])
            elif url in PHOTOS:
                route.fulfill(status=200, content_type="image/jpeg", body=PHOTOS[url])
            elif url == ICON:      # 小圖示：應該被過濾掉
                route.fulfill(status=200, content_type="image/png", body=b"\x89PNG" + b"0" * 200)
            elif url == GONE:
                route.fulfill(status=404, content_type="text/html; charset=utf-8",
                              body="<html><body>找不到此物件</body></html>")
            else:
                route.fulfill(status=204, body="")
        self.ctx.route("**/*", handler)
        return self


def test_crawl_list_to_details_in_real_browser(tmp_path):
    path = str(tmp_path / "b.db")
    conn = db.connect(path)
    crawl.add_seed(conn, LIST)
    try:
        # robots 閘道關掉：這個測試用 route 攔截模擬頁面，閘道若用 urllib 會繞過攔截碰真實網路
        r = crawl.run(conn, lambda: RoutedFetcher(delay=(0, 0), timeout_ms=20_000,
                                                  robots=RobotsGate(enabled=False)),
                      db_path=path, max_pages=10, save_dir=str(tmp_path / "snaps"))
    except Exception as e:
        if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
            pytest.skip(f"Chromium 無法啟動：{e}")
        raise

    assert r["status"] == "ok", r
    assert r["discovered"] == 3                                   # JS 插入的連結有被抓到，about 頁被排除
    assert {(x["source"], x["source_id"]) for x in r["new_listings"]} == {("sinyi", "6128CP"), ("591", "20810925")}
    assert [g["url"] for g in r["suspect"]] == [GONE] and "404" in r["suspect"][0]["reason"]   # 第一次只是疑似
    assert r["dedupe"]["properties"] == 1                         # 591 與信義合併成同一間
    statuses = dict(conn.execute("SELECT url, status FROM crawl_queue").fetchall())
    assert statuses == {LIST: "done", SINYI: "done", S591: "done", GONE: "suspect"}
    assert len(list((tmp_path / "snaps").glob("*.json"))) == 4
    # 快照與截圖存成檔案
    raws = conn.execute("SELECT path, screenshot_path FROM raw_page WHERE listing_id IS NOT NULL").fetchall()
    assert len(raws) == 2 and all(r["path"] and (tmp_path / r["path"]).exists() for r in raws)
    assert all(r["screenshot_path"] and (tmp_path / r["screenshot_path"]).stat().st_size > 1000 for r in raws)
    # 照片：兩個物件頁各 2 張，內容相同只存一份；小圖示被過濾
    # 只抓封面照（Ed 12-04，max_photos 預設 1）：兩頁各抓第一張、內容相同 → photo 列 1、關聯 2、檔案 1
    assert r["photos"] == 2
    assert conn.execute("SELECT COUNT(*) FROM photo").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM listing_photo").fetchone()[0] == 2
    assert len(list((tmp_path / "media").rglob("*.jpg"))) == 1
    assert conn.execute("SELECT COUNT(*) FROM photo WHERE stored=1").fetchone()[0] == 1
