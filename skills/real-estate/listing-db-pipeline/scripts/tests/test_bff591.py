"""bff591 種子：官方列表 API 分頁展開（Ed 2026-12-04 決定）。"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import bff591, crawl, db  # noqa: E402

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


class FakeGate:
    def __init__(self, ok=True):
        self.ok = ok

    def allow(self, url):
        return (True, "") if self.ok else (False, "Disallow: /")


def _fake_pages(monkeypatch, pages):
    """monkeypatch fetch_page：依序回傳 pages=[(total, items), ...]。"""
    calls = []

    def fake(params, first_row):
        calls.append(first_row)
        return pages[len(calls) - 1]
    monkeypatch.setattr(bff591, "fetch_page", fake)
    return calls


def test_params_from_template():
    p = bff591.params_from_template("bff591://sale/list?regionid=1&section=3&price=1500_3500")
    assert p == {"regionid": "1", "section": "3", "price": "1500_3500"}


def test_detail_url_kinds():
    assert bff591.detail_url({"houseid": 21353941}) == \
        "https://sale.591.com.tw/home/house/detail/2/21353941.html"
    assert "/1/" in bff591.detail_url({"houseid": 1, "is_newhouse": True})
    assert bff591.detail_url({}) is None


def test_detail_urls_pagination_and_ads(monkeypatch):
    p1 = (50, [{"houseid": i} for i in range(1, 31)] + [{"houseid": 999, "is_pro_advertisement": 1}])
    p2 = (50, [{"houseid": i} for i in range(31, 51)])
    calls = _fake_pages(monkeypatch, [p1, p2])
    total, urls = bff591.detail_urls({"section": "3"}, gate=FakeGate(), sleep=lambda *_: None,
                                     rng=lambda a, b: a)
    assert total == 50
    assert len(urls) == 50 and "999" not in "".join(urls)
    assert calls == [0, 31]          # 依實際回傳筆數推進 firstRow


def test_detail_urls_robots_block(monkeypatch):
    import pytest
    with pytest.raises(PermissionError):
        bff591.detail_urls({}, gate=FakeGate(ok=False))


def test_expand_seeds_bff_branch(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "b.db"))
    seed_id = crawl.add_seed(conn, "bff591://sale/list?regionid=1&section=3&type=2&category=1&price=1500_3500",
                             every_hours=24, note="中山 BFF 全量")
    urls = ["https://sale.591.com.tw/home/house/detail/2/111.html",
            "https://sale.591.com.tw/home/house/detail/2/222.html"]
    expand = lambda t: (2, list(urls))
    n = crawl.expand_seeds(conn, NOW, bff_expand=expand)
    assert n == 2
    rows = conn.execute("SELECT url, kind, status FROM crawl_queue ORDER BY url").fetchall()
    assert [r["url"] for r in rows] == sorted(urls)
    assert all(r["kind"] == "detail" for r in rows)
    st = conn.execute("SELECT value FROM crawl_state WHERE key=?", (f"bff_seed_{seed_id}",)).fetchone()
    assert "排入新網址 2" in st["value"]
    # 24 小時內不到期：不再展開
    assert crawl.expand_seeds(conn, NOW + timedelta(hours=1), bff_expand=expand) == 0
    # 到期後重複同一批：已在佇列（pending）→ 不重複新增
    assert crawl.expand_seeds(conn, NOW + timedelta(hours=25), bff_expand=expand) == 0
    # robots 擋下：記錄原因、種子仍標記已跑
    def blocked(t):
        raise PermissionError("robots.txt 不允許")
    crawl.expand_seeds(conn, NOW + timedelta(hours=50), bff_expand=blocked)
    st = conn.execute("SELECT value FROM crawl_state WHERE key=?", (f"bff_seed_{seed_id}",)).fetchone()
    assert "不允許" in st["value"]
