"""定時擷取的測試：用假的 fetcher 與可控制的時鐘，不需要網路或瀏覽器。"""
import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import crawl, db, parsers, query  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"
URL_591 = "https://sale.591.com.tw/home/house/detail/2/20810925.html"
URL_SINYI = "https://www.sinyi.com.tw/buy/house/6128CP"
LIST_URL = "https://www.sinyi.com.tw/buy/list/Taipei-city/zhongshan-zone/{page}"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class FakeFetcher:
    """pages：網址 → snapshot dict、Exception，或 callable(url) -> 兩者之一。"""

    def __init__(self, pages, clock):
        self.pages, self.clock, self.calls = pages, clock, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def fetch(self, url, scrolls=1):
        self.calls.append(url)
        page = self.pages.get(url)
        if callable(page):
            page = page(url)
        if page is None:
            page = {"url": url, "status": 404, "text": "找不到頁面"}
        if isinstance(page, Exception):
            raise page
        snap = copy.deepcopy(page)
        snap.setdefault("url", url)
        snap.setdefault("final_url", url)
        snap.setdefault("status", 200)
        snap["fetched_at"] = crawl.iso(self.clock())
        return snap


def list_page(*links):
    return {"status": 200, "title": "中山區買屋", "text": "中山區 共 2 筆物件\n" * 10,
            "links": list(links) + ["https://www.sinyi.com.tw/about", "https://www.sinyi.com.tw/buy/house/list"]}


def detail(name, url, price_text=None):
    snap = fixture(name)
    snap["url"] = url
    if price_text:
        snap["text"] = snap["text"].replace("2,088萬", price_text)
        snap["meta"] = {**snap.get("meta", {}), "description": snap["meta"].get("description", "").replace("2088萬", price_text)}
    return snap


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "c.db")
    conn = db.connect(path)
    clock = Clock()
    pages = {
        LIST_URL.format(page=1): list_page(URL_SINYI + "?utm=a", URL_591),
        LIST_URL.format(page=2): list_page(URL_SINYI),                      # 重複的連結
        URL_591: detail("591_20810925.json", URL_591),
        URL_SINYI: detail("sinyi_6128CP.json", URL_SINYI),
    }
    fetcher = FakeFetcher(pages, clock)

    def run(**kw):
        kw.setdefault("max_pages", 20)
        return crawl.run(conn, lambda: fetcher, db_path=path, now_fn=clock, **kw)
    return conn, clock, pages, fetcher, run, path


# ---------------------------------------------------------------- 佇列

def test_enqueue_canonical_and_kinds(env):
    conn = env[0]
    r = crawl.enqueue(conn, [URL_SINYI + "?a=1#x", URL_SINYI, "https://sale.591.com.tw/?regionid=1", "", "# 註解"])
    assert r == {"added": 2, "requeued": 0, "skipped": 1}
    kinds = dict(conn.execute("SELECT url, kind FROM crawl_queue").fetchall())
    assert kinds == {URL_SINYI: "detail", "https://sale.591.com.tw/?regionid=1": "list"}


def test_seed_expansion_and_schedule(env):
    conn, clock = env[0], env[1]
    crawl.add_seed(conn, LIST_URL, pages=3, every_hours=24)
    assert crawl.expand_seeds(conn, clock()) == 3
    assert crawl.expand_seeds(conn, clock()) == 0               # 還沒到期
    clock.advance(hours=25)
    conn.execute("UPDATE crawl_queue SET status='done'")
    assert crawl.expand_seeds(conn, clock()) == 3               # 到期後重新排入
    with pytest.raises(ValueError):
        crawl.add_seed(conn, "https://x.com/list", pages=2)     # 多頁卻沒有 {page}


# ---------------------------------------------------------------- 正常流程

def test_crawl_discovers_ingests_and_dedupes(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.add_seed(conn, LIST_URL, pages=2)
    r = run()
    assert r["status"] == "ok"
    assert r["discovered"] == 2                                  # 兩頁共 3 個連結，標準化後 2 個
    assert {(x["source"], x["source_id"]) for x in r["new_listings"]} == {("591", "20810925"), ("sinyi", "6128CP")}
    assert fetcher.calls[:2] == [LIST_URL.format(page=1), LIST_URL.format(page=2)]   # 列表頁優先
    assert r["dedupe"]["properties"] == 1                       # 跨平台合併
    assert r["queue_due"] == 0
    assert crawl.run(conn, lambda: fetcher, db_path=env[5], now_fn=clock)["status"] == "idle"


def test_refresh_detects_price_change(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI])
    run()
    conn.execute("UPDATE property SET tier=1")   # 分層後只有比較池/核心會週期覆核
    pages[URL_SINYI] = detail("sinyi_6128CP.json", URL_SINYI, price_text="1,988萬")
    clock.advance(days=3)
    assert run(refresh_days=7)["status"] == "idle"              # 還沒到更新時間
    clock.advance(days=5)
    r = run(refresh_days=7)
    assert r["refresh_queued"] == 1
    assert r["price_changes"] == [{"listing_id": 1, "source": "sinyi", "source_id": "6128CP",
                                   "old": 20_880_000, "new": 19_880_000}]
    ch = crawl.changes(conn, hours=24, now=clock())
    assert len(ch["price_changes"]) == 1 and ch["new_listings"] == []


def test_max_pages_and_time_budget(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI, URL_591])
    r = run(max_pages=1)
    assert r["pages_ok"] == 1 and r["queue_due"] == 1
    r = run(max_minutes=0)
    assert r["pages_ok"] == 0 and "時間上限" in r["note"]


# ---------------------------------------------------------------- 被擋與冷卻

def test_block_triggers_escalating_cooldown(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI], priority=10)
    crawl.enqueue(conn, [URL_591], priority=5)
    pages[URL_SINYI] = {"status": 429, "text": "Too Many Requests"}
    r = run()
    assert r["status"] == "blocked" and fetcher.calls == [URL_SINYI]     # 被擋後立刻停止，不再抓下一頁
    assert r["cooldown_until"] == crawl.iso(clock() + timedelta(hours=2))
    assert conn.execute("SELECT attempts, status FROM crawl_queue WHERE url=?", (URL_SINYI,)).fetchone()[:] == (0, "pending")
    assert run()["status"] == "cooldown"
    clock.advance(hours=2, minutes=1)
    r = run()
    assert r["status"] == "blocked"
    assert r["cooldown_until"] == crawl.iso(clock() + timedelta(hours=6))   # 第二次：6 小時
    clock.advance(hours=7)
    pages[URL_SINYI] = detail("sinyi_6128CP.json", URL_SINYI)
    assert run()["status"] == "ok"
    pages[URL_591] = {"status": 200, "title": "Just a moment...", "text": "Checking your browser"}
    crawl.enqueue(conn, [URL_591])
    assert run()["cooldown_until"] == crawl.iso(clock() + timedelta(hours=2))  # 成功跑完後重新計算


@pytest.mark.parametrize("snap,expect", [
    ({"status": 403, "text": "x" * 100}, "blocked"),
    ({"status": 200, "title": "請完成驗證", "text": "請輸入驗證碼"}, "blocked"),
    ({"status": 200, "text": "正常頁面 " * 500 + " 登入需輸入驗證碼"}, "ok"),     # 長頁面頁尾的字樣不算
    ({"status": 404, "text": "x" * 100}, "gone"),
    ({"status": 200, "final_url": "https://www.sinyi.com.tw/buy/list", "text": "x" * 100}, "gone"),
    ({"status": 200, "text": "  "}, "empty"),
])
def test_classify(snap, expect):
    snap = {"url": URL_SINYI, "final_url": URL_SINYI, **snap}
    assert crawl.classify(snap, "detail")[0] == expect


def test_classify_list_page_uses_links_not_text_length():
    snap = {"url": "https://x.com/list", "status": 200, "text": "三筆物件", "links": ["https://x.com/a"]}
    assert crawl.classify(snap, "list")[0] == "ok"
    assert crawl.classify({**snap, "links": [], "text": ""}, "list")[0] == "empty"


# ---------------------------------------------------------------- 下架

def test_gone_marks_inactive_and_hides_from_search(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI, URL_591])
    run()
    conn.execute("UPDATE property SET tier=1")   # 分層後覆核只對比較池/核心
    pid = conn.execute("SELECT property_id FROM listing WHERE source_id='6128CP'").fetchone()[0]
    pages[URL_SINYI] = {"status": 200, "final_url": "https://www.sinyi.com.tw/buy/list", "text": "列表 " * 50}
    pages[URL_591] = {"status": 200, "text": "此物件已成交，感謝您的關注 " * 10}
    clock.advance(days=8)
    r = run(refresh_days=7)
    assert len(r["suspect"]) == 2 and r["gone"] == []           # 第一次只標記疑似下架
    assert conn.execute("SELECT COUNT(*) FROM listing WHERE is_active=1").fetchone()[0] == 2
    assert run()["status"] == "idle"                            # 確認時間還沒到
    clock.advance(hours=crawl.GONE_CONFIRM_HOURS, minutes=1)
    r = run()
    assert len(r["gone"]) == 2                                  # 第二次仍下架才確定
    assert conn.execute("SELECT COUNT(*) FROM listing WHERE is_active=1").fetchone()[0] == 0
    assert [e["type"] for e in r["events"]] == ["presumed_sold"]
    assert conn.execute("SELECT sale_status FROM property WHERE id=?", (pid,)).fetchone()[0] == "presumed_sold"
    assert query.search(conn)["total"] == 0
    assert query.search(conn, status="presumed_sold")["total"] == 1
    found = query.search(conn, include_inactive=True)
    assert found["total"] == 1 and found["properties"][0]["active_listings"] == 0
    assert query.search(conn, source="sinyi", source_id="6128CP")["properties"][0]["property_id"] == pid
    ch = crawl.changes(conn, 24, now=clock())
    assert len(ch["gone"]) == 2 and [e["type"] for e in ch["events"]] == ["presumed_sold"]


# ---------------------------------------------------------------- 錯誤與重試

def test_transient_errors_backoff_then_fail(env):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI])
    pages[URL_SINYI] = TimeoutError("navigation timeout")
    waits = []
    for _ in range(crawl.MAX_ATTEMPTS):
        r = run()
        assert r["pages_failed"] == 1
        row = conn.execute("SELECT status, next_attempt_at FROM crawl_queue").fetchone()
        if row["status"] == "pending":
            waits.append(datetime.fromisoformat(row["next_attempt_at"]) - clock())
            assert run()["status"] == "idle"                    # 退避期間不會重抓
            clock.advance(hours=10)
    assert waits == [timedelta(hours=1), timedelta(hours=2), timedelta(hours=4)]
    assert conn.execute("SELECT status FROM crawl_queue").fetchone()[0] == "failed"
    assert crawl.retry_failed(conn) == 1


def test_consecutive_errors_stop_run(env):
    conn, clock, pages, fetcher, run, _ = env
    urls = [f"https://www.sinyi.com.tw/buy/house/T{i}X" for i in range(5)]
    for u in urls:
        pages[u] = ConnectionError("network down")
    crawl.enqueue(conn, urls)
    r = run()
    assert r["status"] == "error" and len(fetcher.calls) == crawl.MAX_CONSECUTIVE_ERRORS


def test_parse_error_is_terminal(env, monkeypatch):
    conn, clock, pages, fetcher, run, _ = env
    crawl.enqueue(conn, [URL_SINYI])
    def boom(snap):
        raise KeyError("price")
    monkeypatch.setattr(parsers, "parse", boom)
    r = run()
    assert r["errors"][0]["parser"] and conn.execute("SELECT status FROM crawl_queue").fetchone()[0] == "failed"


def test_lock_prevents_concurrent_runs(env):
    conn, clock, pages, fetcher, run, path = env
    crawl.enqueue(conn, [URL_SINYI])
    lock = Path(path + ".crawl.lock")
    lock.write_text("123")
    assert run()["status"] == "locked"
    import os
    old = lock.stat().st_mtime - (crawl.LOCK_STALE_HOURS + 1) * 3600
    os.utime(lock, (old, old))
    assert run()["status"] == "ok" and not lock.exists()        # 殘留的舊鎖檔會被清除


# ---------------------------------------------------------------- CLI（排程通知的行為）

def test_cli_quiet_and_exit_codes(env, monkeypatch, capsys):
    conn, clock, pages, fetcher, run, path = env
    from housedb import cli, fetch
    monkeypatch.setattr(fetch, "BrowserFetcher", lambda **kw: fetcher)
    monkeypatch.setattr(crawl, "utcnow", clock)

    assert cli.main(["--db", path, "crawl", "--quiet"]) == 0
    assert capsys.readouterr().out == ""                         # 沒事時完全不輸出

    cli.main(["--db", path, "queue", "add", URL_SINYI])
    capsys.readouterr()
    assert cli.main(["--db", path, "crawl", "--quiet"]) == 0
    out = capsys.readouterr().out
    assert "新刊登 1 筆" in out and "sinyi:6128CP" in out

    pages[URL_591] = {"status": 403, "text": "Forbidden " * 20}
    cli.main(["--db", path, "queue", "add", URL_591])
    capsys.readouterr()
    assert cli.main(["--db", path, "crawl", "--quiet"]) == 3      # 被擋 → 非零結束碼，Hermes 會發警示
    assert "被網站阻擋" in capsys.readouterr().out
    assert cli.main(["--db", path, "crawl", "--quiet"]) == 0      # 冷卻中：不輸出、不重複警示
    assert capsys.readouterr().out == ""

    assert cli.main(["--db", path, "--json", "changes", "--hours", "24"]) == 0
    assert len(json.loads(capsys.readouterr().out)["new_listings"]) == 1


def test_cli_notify_errors_only(env, monkeypatch, capsys):
    conn, clock, pages, fetcher, run, path = env
    from housedb import cli, fetch
    monkeypatch.setattr(fetch, "BrowserFetcher", lambda **kw: fetcher)
    monkeypatch.setattr(crawl, "utcnow", clock)
    cli.main(["--db", path, "queue", "add", URL_SINYI])
    capsys.readouterr()
    assert cli.main(["--db", path, "crawl", "--quiet", "--notify", "errors"]) == 0
    assert capsys.readouterr().out == ""                         # 有新刊登，但只通知問題
    pages[URL_591] = {"status": 403, "text": "Forbidden " * 20}
    cli.main(["--db", path, "queue", "add", URL_591])
    capsys.readouterr()
    assert cli.main(["--db", path, "crawl", "--quiet", "--notify", "errors"]) == 3
    assert "被網站阻擋" in capsys.readouterr().out
