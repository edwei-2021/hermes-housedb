"""HTTP 輕通道的測試：本地 http.server 提供 SSR 頁與 JS 殼頁，離線跑完。

驗證快照與 fetch.py 格式相容、文字去掉 script/style、needs_render 判定，
以及 BrowserFetcher(backend="auto") 只在需要渲染時才啟動瀏覽器。
"""
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb.httpfetch import fetch_http, needs_render  # noqa: E402
from housedb.robots import RobotsGate  # noqa: E402

SSR_BODY = "".join(f"<p>第 {i} 個段落：台北市中山區某住宅，權狀 30.5 坪，總價 3,500 萬。</p>"
                   for i in range(25))
SSR_PAGE = f"""<!doctype html><html><head>
<title>中山區漂亮小三房</title>
<meta property="og:title" content="中山區漂亮小三房">
<meta name="description" content="近捷運，權狀30.5坪">
<style>body {{ color: red; }}</style>
</head><body>
<div class="main">{SSR_BODY}</div>
<script>var hidden = "腳本內容不該出現在 text";</script>
<a href="/buy/house/2.html">下一頁</a>
<a href="https://other.example.com/x">外站</a>
<img src="/photos/1.jpg"><img data-src="/photos/2.jpg"><img src="data:image/png;base64,AA">
</body></html>"""

SHELL_PAGE = """<!doctype html><html><head><title>載入中</title></head><body>
<div id="app">價格：${price}｜坪數：${ping}</div>
<noscript>請先啟用 JavaScript 才能瀏覽此網站</noscript>
<script>window.__NUXT__={};</script>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}

    def do_GET(self):
        entry = type(self).routes.get(self.path)
        if entry is None:
            self.send_error(404)
            return
        status, ctype, body = entry
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def server():
    class H(_Handler):
        routes = {"/ssr": (200, "text/html; charset=utf-8", SSR_PAGE.encode("utf-8")),
                  "/shell": (200, "text/html; charset=utf-8", SHELL_PAGE.encode("utf-8")),
                  "/robots.txt": (404, "text/plain", b"")}

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# ---------------------------------------------------------------- fetch_http

def test_snapshot_compatible_with_fetch_py(server):
    snap = fetch_http(server + "/ssr")
    for key in ("url", "final_url", "status", "fetched_at", "title", "text",
                "meta", "links", "images", "html", "xhr"):
        assert key in snap, key
    assert "_screenshot" not in snap and "_images" not in snap
    assert snap["xhr"] == [] and snap["status"] == 200
    assert snap["title"] == "中山區漂亮小三房"
    assert snap["meta"]["og:title"] == "中山區漂亮小三房"
    assert snap["meta"]["description"] == "近捷運，權狀30.5坪"


def test_text_strips_script_style(server):
    snap = fetch_http(server + "/ssr")
    assert "腳本內容不該出現在 text" not in snap["text"]
    assert "color: red" not in snap["text"]
    assert "權狀 30.5 坪" in snap["text"]


def test_links_absolute_and_images_include_lazy(server):
    snap = fetch_http(server + "/ssr")
    assert server + "/buy/house/2.html" in snap["links"]
    assert "https://other.example.com/x" in snap["links"]
    assert server + "/photos/1.jpg" in snap["images"]
    assert server + "/photos/2.jpg" in snap["images"]      # data-src（lazy-load）也算
    assert not [u for u in snap["images"] if u.startswith("data:")]


# ---------------------------------------------------------------- needs_render

def test_ssr_page_does_not_need_render(server):
    assert needs_render(fetch_http(server + "/ssr")) is False


def test_js_shell_needs_render(server):
    assert needs_render(fetch_http(server + "/shell")) is True


def test_needs_render_markers_without_server():
    assert needs_render({"text": "很短", "html": ""}) is True                  # 文字太少
    assert needs_render({"text": "甲" * 500, "html": "x ${price} y"}) is True  # 未渲染模板
    assert needs_render({"text": "甲" * 500, "html": "請啟用 JavaScript"}) is True
    assert needs_render({"text": "甲" * 500, "html": "正常內容"}) is False


# ------------------------------------------------ BrowserFetcher backend=auto

def test_auto_mode_skips_browser_for_ssr(server, tmp_path):
    """SSR 頁：auto 模式用 HTTP 輕通道即可，Chromium 從頭到尾不啟動。"""
    from housedb.fetch import BrowserFetcher
    with BrowserFetcher(delay=(0, 0), backend="auto",
                        robots=RobotsGate(cache_dir=tmp_path, enabled=False)) as f:
        snap = f.fetch(server + "/ssr")
        assert snap["title"] == "中山區漂亮小三房"
        assert snap["xhr"] == []
        assert f.ctx is None        # 瀏覽器沒被啟動
    assert f.ctx is None


def test_auto_backend_validation(tmp_path):
    from housedb.fetch import BrowserFetcher
    with pytest.raises(ValueError):
        BrowserFetcher(backend="magic")


def test_auto_mode_escalates_to_playwright_for_shell(server, tmp_path):
    """JS 殼頁：輕通道判定需要渲染 → 升級 Playwright 取得渲染後的文字。"""
    pw = pytest.importorskip("playwright.sync_api")
    from housedb.fetch import BrowserFetcher
    with BrowserFetcher(delay=(0, 0), backend="auto", timeout_ms=15_000,
                        screenshot=False,
                        robots=RobotsGate(cache_dir=tmp_path, enabled=False)) as f:
        try:
            snap = f.fetch(server + "/shell")
        except Exception as e:
            if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
                pytest.skip(f"Chromium 無法啟動：{e}")
            raise
        assert f.ctx is not None                      # 確實升級到渲染層
        # 渲染層的 innerText 不會含 <noscript> 的提示文字（HTTP 層的 html 欄位才會含）
        assert "啟用 JavaScript" not in snap["text"]
        assert "啟用 JavaScript" in snap["html"]
    assert f.ctx is None
