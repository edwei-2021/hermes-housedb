"""5A∪1127A 聯集全覆蓋：591 租屋列表展開、車位 xkind、租屋/車位詳情補欄。

Ed 2026-12-06：以 housedb 為 1127A 資料層，池＝5A 與 1127A 條件聯集
（台北市九區、全價格帶、出售＋套房出租＋車位售租）。
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import bff591, crawl, db, spa591  # noqa: E402
from housedb.parsers import s591  # noqa: E402

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


class FakeGate:
    def allow(self, url):
        return True, ""


# ------------------------------------------------------------------ 列表頁解析

def test_parse_list_page_basic():
    html = ('<div class="item" data-id="22399555"><p>中正區 獨立套房 '
            '13.75坪 5F 40,000元/月</p></div>'
            '<div class="item" data-id="22310382"><p>中正區 車位 6坪 '
            '平面式 4,000元/月</p></div>'
            '<div class="banner">廣告沒有 data-id</div>'
            '<div class="item" data-id="abc">壞 id</div>')
    rows = spa591.parse_list_page(html)
    assert rows == [{"id": "22399555", "ping": 13.75},
                    {"id": "22310382", "ping": 6.0}]


def _rent_html(n, base=22000000):
    cards = "".join(
        f'<div class="item" data-id="{base + i}"><p>{10 + i}坪</p></div>'
        for i in range(n))
    return "<html>" + cards + "</html>"


def test_spa591_detail_urls_pagination_and_maxping():
    pages = {1: _rent_html(30, 22000000), 2: _rent_html(3, 22010000),
             3: _rent_html(0), 4: _rent_html(0)}
    calls = []

    def fake_fetch(params, page):
        calls.append(page)
        return pages.get(page, "")

    # 無 maxping：全收；連續兩頁短才停
    total, urls = spa591.detail_urls(
        {"region": "1", "section": "3", "kind": "2"},
        gate=FakeGate(), fetch_page=fake_fetch, sleep=lambda s: None,
        rng=lambda a, b: 0)
    assert len(urls) == 33 and urls[0] == "https://rent.591.com.tw/22000000"
    assert calls == [1, 2, 3]

    # maxping=12：10、11、12 坪收，13 起排除
    calls.clear()
    total, urls = spa591.detail_urls(
        {"region": "1", "section": "3", "kind": "2", "maxping": "12"},
        gate=FakeGate(), fetch_page=fake_fetch, sleep=lambda s: None,
        rng=lambda a, b: 0)
    assert len(urls) == 3 + 3  # 每頁前 3 張 ≤12 坪
    for u in urls:
        assert u.startswith("https://rent.591.com.tw/22")


def test_spa591_seed_expansion(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    sid = crawl.add_seed(conn, "spa591rent://list?region=1&section=3&kind=2&maxping=12",
                         1, 24, "test")

    def fake_expand(template):
        return 2, ["https://rent.591.com.tw/22000001", "https://rent.591.com.tw/22000002"]

    # expand_seeds 只內建 bff591/spa591 分派；用 monkeypatch 換掉實體抓取
    orig = spa591.detail_urls
    spa591.detail_urls = lambda params, **kw: (2, ["https://rent.591.com.tw/22000001",
                                                   "https://rent.591.com.tw/22000002"])
    try:
        n = crawl.expand_seeds(conn, NOW)
    finally:
        spa591.detail_urls = orig
    assert n == 2
    rows = conn.execute("SELECT url, kind, seed_id FROM crawl_queue").fetchall()
    assert {(r["url"], r["seed_id"]) for r in rows} == {
        ("https://rent.591.com.tw/22000001", sid),
        ("https://rent.591.com.tw/22000002", sid)}
    state = conn.execute("SELECT value FROM crawl_state WHERE key = ?",
                         (f"spa_seed_{sid}",)).fetchone()
    assert state and "排入新網址 2" in state["value"]


# ------------------------------------------------------------------ 車位 xkind

def test_bff591_xkind_filters_client_side(monkeypatch):
    sent = []

    def fake(params, first_row):
        sent.append(dict(params))
        return 3, [{"houseid": "21302423", "kind": 8},
                   {"houseid": "21000001", "kind": 2},
                   {"houseid": "21302424", "kind": "8"}]

    monkeypatch.setattr(bff591, "fetch_page", fake)
    total, urls = bff591.detail_urls(
        {"regionid": "1", "section": "3", "xkind": "8"}, sleep=lambda s: None,
        rng=lambda a, b: 0)
    assert urls == ["https://sale.591.com.tw/home/house/detail/2/21302423.html",
                    "https://sale.591.com.tw/home/house/detail/2/21302424.html"]
    assert "xkind" not in sent[0]  # 不送進 API


# ------------------------------------------------------------------ 詳情頁補欄

def _snap(url, text, html="", meta=None):
    return {"url": url, "text": text, "html": html, "meta": meta or {}, "title": ""}


def test_rent_hero_enrichment():
    text = ("租屋\n待租物件\n所有物件\n房東出租\n整層住家\n地圖找房\n"
            "獨立套房\n捷運找房\n分租套房\n學校找房\n雅房\n"
            "東門站永康街商圈漂亮裝潢獨立門牌\n台北市\n中正區\n獨立套房\nR22399555\n"
            "東門站永康街商圈漂亮裝潢獨立門牌\n近捷運\n拎包入住\n有電梯\n獨立套房\n"
            "13.75坪\n5F/12F\n電梯大樓\n40,000\n元/月\n押金二個月租金\n"
            "位置與周邊\n地 址:\n中正區信義路二段\n所屬社區:\n金華麗多\n")
    d = s591.parse(_snap("https://rent.591.com.tw/22399555", text))
    assert d["source_id"] == "22399555"
    assert d["listing_type"] == "rent"
    assert d["price"] == 40000
    assert d["building_ping"] == 13.75
    assert d["floor"] == "5F/12F"
    assert d["building_type"] == "電梯大樓"
    assert d["extra"]["rent_kind"] == "獨立套房"
    assert d["extra"]["community"] == "金華麗多"
    assert d["district"] == "中正區"
    assert d["road"] and "信義路" in d["road"]


def test_rent_price_meta_fallback_wins_over_nothing():
    # meta description 已有價格時不重複補
    snap = _snap("https://rent.591.com.tw/22400000", "雅房\n8.5坪\n元/月\n",
                 meta={"description": "中正區雅房 12,000元/月"})
    d = s591.parse(snap)
    assert d["price"] == 12000


def test_parking_sale_coords_and_kind():
    html = ('<script>var map={"latitude":25.025539,"longitude":121.522534,'
            '"address":""};</script>')
    text = ("車位出售\n台北市\n中正區\n台北市中正區…車位\n"
            "6.51坪\n權狀坪數\n1,200,000\n")
    d = s591.parse(_snap("https://sale.591.com.tw/home/house/detail/2/21302423.html",
                         text, html=html,
                         meta={"og:title": "中正區新生南路車位出售"}))
    assert d["kind"] == "車位"
    assert d["coords"] and abs(d["coords"][0][0] - 25.025539) < 1e-6
    assert d["building_ping"] == 6.51


def test_parking_rent_park_type_and_pin_coord():
    html = 'x = [["永春站", "25.045512", "121.564033", "距房屋約"]]'
    text = ("好停中正!建中旁泉州街室內平面大車位4000元\n台北市\n中正區\n車位\nR22310382\n"
            "6坪\n室內地下\n平面式\n4,000\n元/月\n地 址:\n中正區泉州街4號\n")
    d = s591.parse(_snap("https://rent.591.com.tw/22310382", text, html=html))
    assert d["kind"] == "車位"
    assert d["extra"]["park_type"] == "平面式"
    assert d["price"] == 4000
    assert d["coords"] and abs(d["coords"][0][0] - 25.045512) < 1e-6
    assert d["building_ping"] == 6.0


def test_sale_normal_page_not_mislabeled_parking():
    text = ("中古屋出售\n台北市\n中山區\n林森北路\n28.5坪\n3F/14F\n電梯大樓\n"
            "2,588萬\n20993725\n車位：有\n公設比：31%\n")
    d = s591.parse(_snap("https://sale.591.com.tw/home/house/detail/2/20993725.html",
                         text))
    assert d["kind"] != "車位"
    assert d["building_ping"] == 28.5
    assert abs(float(d["public_ratio"]) - 0.31) < 1e-9


def test_claim_is_atomic(tmp_path):
    """多工作程併行：兩個連線同時 claim 不得拿到同一筆。"""
    import datetime
    import sqlite3
    from housedb import crawl, db
    p = str(tmp_path / "c.db")
    db.connect(p).close()
    c1 = sqlite3.connect(p, timeout=10)
    c1.row_factory = sqlite3.Row
    c2 = sqlite3.connect(p, timeout=10)
    c2.row_factory = sqlite3.Row
    for i in range(2):
        crawl.enqueue(c1, [f"https://sale.591.com.tw/home/house/detail/2/{21000001 + i}.html"])
    c1.commit()
    now = datetime.datetime.now(datetime.timezone.utc)
    a = crawl.pick_next(c1, now, claim=True)   # 認領即 commit（實作內建）
    b = crawl.pick_next(c2, now, claim=True)
    assert a and b and a["url"] != b["url"]
    assert c1.execute("SELECT COUNT(*) FROM crawl_queue WHERE status='pending'").fetchone()[0] == 0
    assert c1.execute("SELECT COUNT(*) FROM crawl_queue WHERE status='leased'").fetchone()[0] == 2
