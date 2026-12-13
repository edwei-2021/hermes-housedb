"""更新分層（tier）測試：sync-reports 抽取、enqueue_refresh 分層、watch 標記。
unittest 純 stdlib 可跑：python3 tests/test_watch.py
"""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import crawl, db, watch  # noqa: E402


def _listing(conn, source_id, tier=2):
    url = f"https://sale.591.com.tw/home/house/detail/2/{source_id}.html"
    conn.execute("INSERT INTO property (kind, primary_url, tier) VALUES ('sale', ?, ?)",
                 (url, tier))
    pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO listing (property_id, source, source_id, url, "
                 "listing_type, attrs) VALUES (?, '591', ?, ?, 'sale', '{}')",
                 (pid, source_id, url))
    conn.execute("INSERT INTO crawl_queue (url, kind, status, done_at) "
                 "VALUES (?, 'detail', 'done', ?)", (url, db.now()))
    return pid, url


class TierRefreshTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def test_migrate_adds_tier(self):
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(property)")}
        self.assertIn("tier", cols)
        self.assertIn("tier_updated_at", cols)

    def test_enqueue_refresh_tiered(self):
        now = datetime.now(timezone.utc)
        _, u0 = _listing(self.conn, "20000001", tier=0)
        _, u1 = _listing(self.conn, "20000002", tier=1)
        _, u2 = _listing(self.conn, "20000003", tier=2)
        old = crawl.iso(now - timedelta(days=20))
        self.conn.execute("UPDATE crawl_queue SET done_at=?", (old,))  # 全 20 天前抓過

        n = crawl.enqueue_refresh(self.conn, now, days=14, limit=100)
        pend = {r[0] for r in self.conn.execute(
            "SELECT url FROM crawl_queue WHERE status='pending'")}
        self.assertEqual(n, 2)              # tier0+tier1 排入；tier2 長尾不覆核
        self.assertIn(u0, pend)
        self.assertIn(u1, pend)
        self.assertNotIn(u2, pend)

        # tier0 抓過未滿 1 天、tier1 未滿 14 天 → 不排（重置為 done 模擬新週期）
        self.conn.execute("UPDATE crawl_queue SET status='done', done_at=?",
                          (crawl.iso(now - timedelta(days=2)),))
        self.assertEqual(crawl.enqueue_refresh(self.conn, now, days=14, limit=100), 1)

    def test_limit_zero_disables(self):
        _listing(self.conn, "20000004", tier=0)
        self.conn.execute("UPDATE crawl_queue SET done_at=?",
                          (crawl.iso(datetime.now(timezone.utc) - timedelta(days=20)),))
        self.assertEqual(crawl.enqueue_refresh(self.conn, datetime.now(timezone.utc),
                                               days=14, limit=0), 0)


class SyncReportsTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._orig = watch.REPORT_DIRS
        watch.REPORT_DIRS = (str(self.dir),)

    def tearDown(self):
        watch.REPORT_DIRS = self._orig
        self.tmp.cleanup()

    def test_sync_promotes_cited_and_keeps_core(self):
        _listing(self.conn, "21123431")
        _listing(self.conn, "20972216")
        _listing(self.conn, "20000009")
        (self.dir / "任務1127A-合江街-2026-12-14.md").write_text(
            "第一筆 https://sale.591.com.tw/home/house/detail/2/21123431.html 2480萬\n"
            "第二筆 https://sale.591.com.tw/home/house/detail/2/20972216.html\n"
            "干擾項 0912345678 與 20261214 不是掛牌碼\n", encoding="utf-8")

        st = watch.sync_tiers(self.conn, days=30)
        self.assertEqual((st["codes"], st["matched"], st["promoted"]), (2, 2, 2))
        self.assertEqual(st["unmatched"], 0)
        tiers = dict(self.conn.execute(
            "SELECT source_id, p.tier FROM listing l JOIN property p ON p.id=l.property_id"
        ).fetchall())
        self.assertEqual(tiers["20000009"], 2)      # 未引用維持長尾

        # 升核心後 sync 不會降回 tier1
        r = watch.add_watch(self.conn, source="591", source_id="21123431", tier=0)
        self.assertTrue(r["ok"])
        st = watch.sync_tiers(self.conn, days=30)
        self.assertEqual(st["already_core"], 1)
        self.assertEqual(watch.tier_stats(self.conn), {"0": 1, "1": 1, "2": 1})

    def test_backup_dirs_and_old_files_excluded(self):
        _listing(self.conn, "20000005")
        _listing(self.conn, "20000006")
        bak = self.dir / "data_bak_pre_hub_1208"
        bak.mkdir()
        (bak / "old.json").write_text(
            "https://sale.591.com.tw/home/house/detail/2/20000005.html", encoding="utf-8")
        old_file = self.dir / "stale.md"
        old_file.write_text(
            "https://sale.591.com.tw/home/house/detail/2/20000006.html", encoding="utf-8")
        t = time.time() - 60 * 86400
        os.utime(old_file, (t, t))
        # 備份目錄永遠排除（即使放寬到 365 天，仍只剩 60 天前的舊檔）
        self.assertEqual(watch.sync_tiers(self.conn, days=365)["codes"], 1)
        # 超過天數門檻後舊檔也不進引用集
        self.assertEqual(watch.sync_tiers(self.conn, days=30)["codes"], 0)

    def test_add_watch_unknown_code_fails_loudly(self):
        r = watch.add_watch(self.conn, source="591", source_id="99999999", tier=0)
        self.assertFalse(r["ok"])
        self.assertIn("99999999", r["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
