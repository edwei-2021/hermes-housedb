"""快照瘦身與截圖轉檔測試。"""
import gzip
import io
import json

from housedb import slim, store

PAGE = """<html><head><meta charset="utf-8"><meta name="description" content="中山區電梯大樓">
<style>.x{color:red}</style><script>window.app={recommend:[1,2,3]}</script></head>
<body><header class="nav-top">SiteNav</header>
<div class="sale-detail" id="main">
<h1>中山區電梯大樓 3房2衛</h1>
<p>總價 3,200 萬｜權坪 32 坪｜4/12 樓</p>
<a href="https://sale.591.com.tw/detail/1-2-58000000">物件連結</a>
<img src="https://pic.591.com.tw/p/1.jpg" alt="客廳">
</div>
<div class="footer-banner">推薦物件 建國市場 待售中</div>
<form><input name="q" value="搜"></form></body></html>"""


def test_slim_keeps_property_removes_controls():
    s = slim.slim_html(PAGE)
    assert "總價 3,200 萬" in s
    assert "中山區電梯大樓" in s          # meta content 保留
    assert "href=" in s and "pic.591.com.tw" in s
    assert "window.app" not in s and "recommend" not in s
    assert "color:red" not in s
    assert "class=" not in s and "id=" not in s
    assert 'name="q"' not in s


def test_save_snapshot_html_switch(tmp_path):
    """HTML 保留開關（Ed 12-04）：預設不保留 HTML，只留文字＋溯源；keep_html 才存瘦身版。"""
    import hashlib
    snap = {"url": "u", "final_url": "u", "fetched_at": "2026-12-04T00:00:00+08:00",
            "html": PAGE, "text": "總價 3,200 萬"}
    rel, sha, size = store.save_snapshot(tmp_path, 1, snap)          # 預設＝不保留
    loaded = store.load_snapshot(tmp_path, rel)
    assert "html" not in loaded and loaded["text"] == "總價 3,200 萬"
    assert loaded["html_original_sha256"] == hashlib.sha256(PAGE.encode()).hexdigest()
    assert loaded["html_original_bytes"] == len(PAGE.encode())
    rel2, _, size2 = store.save_snapshot(tmp_path, 2, snap, keep_html=True)
    l2 = store.load_snapshot(tmp_path, rel2)
    assert l2["html_slimmed"] is True and "window.app" not in l2["html"]
    rel3, _, size3 = store.save_snapshot(tmp_path, 3, l2, keep_html=True)   # 冪等
    assert size3 <= size2


def test_save_screenshot_webp(tmp_path):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (200, 3000), (120, 130, 140)).save(buf, "JPEG", quality=90)
    rel = store.save_screenshot(tmp_path, 9, "2026-12-04T00:00:00+08:00", buf.getvalue())
    assert rel.endswith(".webp")
    data = (tmp_path / rel).read_bytes()
    im = Image.open(io.BytesIO(data))
    assert im.format == "WEBP"
