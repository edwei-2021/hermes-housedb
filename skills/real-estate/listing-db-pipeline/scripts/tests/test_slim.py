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


def test_save_snapshot_slims_and_keeps_provenance(tmp_path):
    snap = {"url": "u", "final_url": "u", "fetched_at": "2026-12-04T00:00:00+08:00",
            "html": PAGE, "text": "總價 3,200 萬"}
    rel, sha, size = store.save_snapshot(tmp_path, 1, snap)
    loaded = store.load_snapshot(tmp_path, rel)
    assert loaded["html_slimmed"] is True
    assert loaded["html_original_bytes"] == len(PAGE.encode())
    import hashlib
    assert loaded["html_original_sha256"] == hashlib.sha256(PAGE.encode()).hexdigest()
    assert "window.app" not in loaded["html"]
    assert loaded["text"] == "總價 3,200 萬"
    # 冪等：再瘦一次大小穩定
    rel2, _, size2 = store.save_snapshot(tmp_path, 1, loaded)
    assert size2 <= size


def test_save_screenshot_webp(tmp_path):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (200, 3000), (120, 130, 140)).save(buf, "JPEG", quality=90)
    rel = store.save_screenshot(tmp_path, 9, "2026-12-04T00:00:00+08:00", buf.getvalue())
    assert rel.endswith(".webp")
    data = (tmp_path / rel).read_bytes()
    im = Image.open(io.BytesIO(data))
    assert im.format == "WEBP"
