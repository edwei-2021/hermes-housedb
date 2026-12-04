"""robots 閘道的測試：全部離線，用 threading.http.server 模擬站點的 robots.txt。

涵蓋：全放行／路径封鎖／群組比對／Crawl-delay／最長規則勝出／空 Disallow／
404 與連不上時放行／24 小時快取／整合（BrowserFetcher.fetch 拋错、
fetch_many 記 robots_disallowed、crawl 暫停來源並停用種子）。
"""
import copy
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import crawl, db  # noqa: E402
from housedb.robots import RobotsBlockedError, RobotsGate, decide, parse_robots  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}      # path -> (status, content_type, body: bytes)
    hits: list = []

    def do_GET(self):
        type(self).hits.append(self.path)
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

    def log_message(self, format, *args):     # 測試期間安靜
        pass


@pytest.fixture
def site(tmp_path, monkeypatch):
    """啟動本地伺服器；回傳 (base_url, set_route, hits)。robots 快指到 tmp。"""

    class H(_Handler):
        routes, hits = {}, []

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def route(path, body, status=200, ctype="text/plain; charset=utf-8"):
        H.routes[path] = (status, ctype, body.encode("utf-8") if isinstance(body, str) else body)

    yield base, route, H.hits
    server.shutdown()


def gate(tmp_path, **kw) -> RobotsGate:
    return RobotsGate(cache_dir=tmp_path / "robots-cache", **kw)


# ---------------------------------------------------------------- 語意單元

def test_decide_longest_disallow_wins_over_allow():
    rules = parse_robots("User-agent: *\nDisallow: /public/\nAllow: /public/ok\n")["groups"][0][1]
    assert decide(rules, "/public/ok")[0] is True          # 較長的 Allow 勝出
    ok, why = decide(rules, "/public/other")
    assert ok is False and why == "Disallow: /public/"     # 否則 Disallow 擋下


def test_decide_empty_disallow_allows_everything():
    rules = parse_robots("User-agent: *\nDisallow:\n")["groups"][0][1]
    assert decide(rules, "/anything/goes") == (True, "沒有符合的規則")


def test_crawl_delay_parsed_but_unused():
    parsed = parse_robots("User-agent: *\nCrawl-delay: 5\nDisallow: /x\n")
    assert parsed["crawl_delay"] == 5.0
    assert decide(parsed["groups"][0][1], "/y")[0] is True


# ---------------------------------------------------------------- 站點行為

def test_fully_open_site_allows(site, tmp_path):
    base, route, hits = site
    route("/robots.txt", "User-agent: *\nAllow: /\nDisallow:\n")
    ok, reason = gate(tmp_path).allow(base + "/house/1.html")
    assert ok and "Allow: /" in reason               # 全放行：Allow / 命中


def test_path_disallow_blocks_only_that_path(site, tmp_path):
    base, route, hits = site
    route("/robots.txt", "User-agent: *\nDisallow: /private/\n")
    g = gate(tmp_path)
    ok, reason = g.allow(base + "/private/secret.html")
    assert ok is False and "Disallow: /private/" in reason
    assert g.allow(base + "/public/a.html")[0] is True
    with pytest.raises(RobotsBlockedError) as e:
        g.check(base + "/private/x")
    assert e.value.url.endswith("/private/x") and "Disallow" in e.value.rule


def test_user_agent_group_match(site, tmp_path):
    base, route, _ = site
    route("/robots.txt",
          "User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nDisallow: /private/\n")
    # 預設 UA 不屬於 BadBot 群組 → 適用 '*' 群組
    assert gate(tmp_path).allow(base + "/public")[0] is True
    assert gate(tmp_path / "g2").allow(base + "/private/a")[0] is False
    # 被點名的 UA → 適用 BadBot 群組，整個站都被擋
    g = gate(tmp_path / "g3", ua="BadBot/2.0")
    ok, reason = g.allow(base + "/public")
    assert ok is False and reason.endswith("Disallow: /")


def test_robots_404_and_unreachable_allow(site, tmp_path):
    base, route, hits = site        # 沒有 /robots.txt 这条路 → 404
    ok, reason = gate(tmp_path).allow(base + "/any")
    assert ok and "放行" in reason and "/robots.txt" in hits
    # 連不上（本機沒人聽的 port）→ 放行
    ok2, reason2 = gate(tmp_path / "g2").allow("http://127.0.0.1:9/whatever")
    assert ok2 and "無法取得" in reason2


def test_robots_cached_24h(site, tmp_path):
    base, route, hits = site
    route("/robots.txt", "User-agent: *\nDisallow: /no/\n")
    g = gate(tmp_path)
    assert g.allow(base + "/a")[0] is True
    assert g.allow(base + "/b")[0] is True          # 第二次用快取
    assert hits.count("/robots.txt") == 1


# ---------------------------------------------------------------- 整合

SSR_HTML = "<!doctype html><html><head><title>好讀的頁面</title></head><body>" + \
    "".join(f"<div>第 {i} 行物件資料，內容足夠長以通過輕通道判定。</div>" for i in range(60)) + \
    "</body></html>"


def test_fetcher_checks_robots_before_fetching(site, tmp_path):
    """被擋的網址：fetch 先拋 RobotsBlockedError，之後完全沒有頁面請求。"""
    from housedb.fetch import BrowserFetcher
    base, route, hits = site
    route("/robots.txt", "User-agent: *\nDisallow: /detail/\n")
    route("/detail/1.html", SSR_HTML, ctype="text/html; charset=utf-8")
    with BrowserFetcher(delay=(0, 0), backend="auto", robots=gate(tmp_path)) as f:
        with pytest.raises(RobotsBlockedError):
            f.fetch(base + "/detail/1.html")
    assert "/detail/1.html" not in hits             # 擷取前就被閘道攔下


def test_fetch_many_records_robots_disallowed(site, tmp_path):
    """fetch_many：被擋的網址記 error='robots_disallowed'，同批其他網址照常抓。
    （SSR 頁走 HTTP 輕通道即可，整個測試不需要瀏覽器。）"""
    from housedb.fetch import fetch_many
    base, route, _ = site
    route("/robots.txt", "User-agent: *\nDisallow: /detail/\n")
    route("/list/a", SSR_HTML, ctype="text/html; charset=utf-8")
    results, failed = fetch_many([base + "/detail/1.html", base + "/list/a"],
                                 delay=(0, 0), photos=False, backend="auto",
                                 robots=gate(tmp_path))
    assert [s["url"] for s, _ in results] == [base + "/list/a"]
    assert len(failed) == 1 and failed[0]["error"] == "robots_disallowed"


# ------------------------------------------------- crawl：暫停來源，交人工決定

LIST = "https://www.sinyi.com.tw/buy/list/test/1"
BLOCKED = "https://www.sinyi.com.tw/buy/house/9999PB"   # 符合 detail_re，才會被從列表頁發現


class Clock:
    def __call__(self):
        from datetime import datetime, timezone
        return datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)


class FakeFetcher:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def fetch(self, url, scrolls=1):
        self.calls.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        snap = copy.deepcopy(page)
        snap.setdefault("url", url)
        snap.setdefault("final_url", url)
        snap.setdefault("status", 200)
        return snap


def test_crawl_pauses_robots_blocked_source(tmp_path):
    path = str(tmp_path / "r.db")
    conn = db.connect(path)
    crawl.add_seed(conn, LIST)
    pages = {LIST: {"status": 200, "title": "買屋", "text": "列表頁" * 50,
                    "links": [BLOCKED, "https://www.sinyi.com.tw/about"]},
             BLOCKED: RobotsBlockedError(BLOCKED, "Disallow: /private/")}
    fetcher = FakeFetcher(pages)
    r = crawl.run(conn, lambda: fetcher, db_path=path, now_fn=Clock(), max_pages=10)

    assert r["status"] == "ok"
    assert [x["url"] for x in r["robots_paused"]] == [BLOCKED]
    row = conn.execute("SELECT status, last_error FROM crawl_queue WHERE url = ?",
                       (BLOCKED,)).fetchone()
    assert row[0] == "paused" and "robots_disallowed" in row[1]
    assert conn.execute("SELECT enabled FROM crawl_seed WHERE url_template = ?",
                        (LIST,)).fetchone()[0] == 0        # 來源被停用，等人決定
    assert not r["errors"]                                   # 不算抓取失敗、不重試
    # 再跑一次：paused 的網址不會被重試
    fetcher.calls.clear()
    crawl.run(conn, lambda: fetcher, db_path=path, now_fn=Clock(), max_pages=10)
    assert BLOCKED not in fetcher.calls
