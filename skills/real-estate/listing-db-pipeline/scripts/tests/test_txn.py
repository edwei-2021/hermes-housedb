"""實價登錄 txn_record 層測試（Ed 12-13 動工）。unittest 純 stdlib 可跑：
    python3 tests/test_txn.py   或   python3 -m pytest tests/test_txn.py
涵蓋：TM2 反解對外驗證、曆/樓層解析、匯入冪等與更正覆寫、配對閘門。
"""
import io
import json
import os
import sqlite3
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, txn  # noqa: E402

DOOR_DB = txn.DOOR_DB_DEFAULT


class TestProjection(unittest.TestCase):
    def test_roc_dates(self):
        self.assertEqual(txn.roc_ymd("1150902"), "2026-09-02")
        self.assertIsNone(txn.roc_ymd("115092"))         # 6 碼非實登格式，拒絕
        self.assertIsNone(txn.roc_ymd(""))
        self.assertIsNone(txn.roc_ymd("1151332"))
        self.assertEqual(txn.roc_ym("0640723"), "1975-07")

    def test_floor_parsing(self):
        self.assertEqual(txn.fl_no("11層"), 11)
        self.assertEqual(txn.fl_no("三層，騎樓"), 3)
        self.assertEqual(txn.fl_no("十二層"), 12)
        self.assertEqual(txn.fl_no("B1"), -1)
        self.assertIsNone(txn.fl_no("无"))

    @unittest.skipUnless(os.path.exists(DOOR_DB), "門牌庫不在本机")
    def test_tm2_matches_official_anchor(self):
        """對外驗證（座標教訓 11-13）：龍江路215號 TWD97 反解後必須貼
        data.taipei 官方 WGS84（25.056685,121.540630，12-13 信義錨 ±6m 實測）。"""
        conn = sqlite3.connect(f"file:{DOOR_DB}?mode=ro&immutable=1", uri=True)
        row = conn.execute(
            "select e,n from door where road='龍江路' and hao in ('215','215號') "
            "and xiang='' and nong='' limit 1").fetchone()
        self.assertIsNotNone(row, "門牌庫找不到龍江路215號")
        lat, lng = txn.tm2_to_wgs84(*row)
        self.assertLess(abs(lat - 25.056685), 3e-6)
        self.assertLess(abs(lng - 121.540630), 3e-6)


def _fake_zip(tmpdir):
    """最小季池：2 筆 sale（同 case 的第二版模擬更正覆寫）+ 英文列。"""
    def csv_text(total, note):
        head = ("鄉鎮市區,編號,交易年月日,土地位置建物門牌,交易標的,建物型態,"
                "建物移轉總面積平方公尺,單價元平方公尺,總價元,移轉層次,總樓層數,備註\n")
        eng = ("The villages,case_no,Trading date,address,target,type,"
               "shift area,unit price,total price,floor,floor sum,note\n")
        r1 = (f"中山區,A1,1150902,中山北路一段100巷3弄5號,房地(土地+建物),公寓,"
              f"99.17,300000,{total},三層,五層,{note}\n")
        return head + eng + r1
    p = Path(tmpdir) / "999S1.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("a_lvr_land_a.csv", csv_text(28_000_000, ""))
        z.writestr("a_lvr_land_b.csv", "鄉鎮市區,編號,交易年月日\n")
    return str(p)


class TestImport(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        txn.ensure_table(self.conn)

    def _count(self):
        return self.conn.execute("select count(*) from txn_record").fetchone()[0]

    def test_import_idempotent_and_overwrite(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = _fake_zip(td)
            st = txn.import_zip(self.conn, p, "999S1", city="a", door_geo=None)
            self.assertEqual(st["sale"]["rows"], 1)
            self.assertEqual(self._count(), 1)
            txn.import_zip(self.conn, p, "999S1", city="a", door_geo=None)
            self.assertEqual(self._count(), 1)          # 冪等
            row = self.conn.execute(
                "select ymd,area_m2,total,district,note,raw from txn_record").fetchone()
            self.assertEqual(row[0], "2026-09-02")       # 民國日
            self.assertEqual(row[2], 28_000_000)
            self.assertEqual(row[3], "中山區")
            self.assertIn("建物移轉總面積平方公尺", json.loads(row[5]))  # 原樣全存
            # 更正＝同案號覆寫（新值為準）
            p2 = Path(td) / "999S1b.zip"
            with zipfile.ZipFile(p2, "w") as z:
                base = zipfile.ZipFile(p).read("a_lvr_land_a.csv").decode()
                z.writestr("a_lvr_land_a.csv", base.replace("28000000", "29000000")
                           .replace(",\n", ",已更正\n"))
            txn.import_zip(self.conn, str(p2), "999S1", city="a", door_geo=None)
            self.assertEqual(self._count(), 1)
            self.assertEqual(
                tuple(self.conn.execute("select total,note from txn_record").fetchone()),
                (29_000_000, "已更正"))


class _StubGeo:
    def __init__(self, g):
        self.g = g

    def geo(self, addr):
        return self.g


class TestMatch(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        txn.ensure_table(self.conn)

    def _prop(self, road="中山北路", ping=30.0, floor=3):
        return self.conn.execute(
            "INSERT INTO property (kind,city,district,road,lat,lng,building_type,floor,"
            "total_floors,building_ping) VALUES ('住宅','台北市','中山區',?,25.07,121.52,"
            "'公寓',?,5,?)", (road, floor, ping)).lastrowid

    def _listing(self, pid, gone_at, active=0):
        self.conn.execute(
            "INSERT INTO listing (source,source_id,listing_type,kind,url,attrs,"
            "property_id,is_active,first_seen,last_seen,gone_at) "
            "VALUES ('591',?,'sale','住宅','https://t/1','{}',?,?,NULL,NULL,?)",
            (f"S{pid}", pid, active, gone_at))
        return self.conn.execute("select max(id) from listing").fetchone()[0]

    def _txn(self, ymd, area_m2=99.17, floor="三層", case="T1"):
        self.conn.execute(
            "INSERT INTO txn_record (season,ttype,case_no,ymd,district,door,area_m2,"
            "floor_src,raw) VALUES ('999S1','sale',?,?, '中山區','中山北路一段100巷3弄5號',"
            "?,?,'{}')", (case, ymd, area_m2, floor))

    def _gone_txn(self):
        self.conn.execute("INSERT INTO schema_meta(key,value) VALUES ('x','y') "
                          "ON CONFLICT(key) DO NOTHING")

    def test_match_gates(self):
        pid = self._prop()
        lid = self._listing(pid, "2026-09-20T00:00:00+00:00")
        self._txn("2026-10-05")                          # 下架後 15 天成交 → 配
        st = txn.match_txn(self.conn)
        self.assertEqual(st["matched"], 1)
        got = self.conn.execute("select listing_id,property_id,match_score from txn_record"
                                ).fetchone()
        self.assertEqual(got[:2], (lid, pid))
        ev = [tuple(r) for r in
              self.conn.execute("select type,listing_id from property_event").fetchall()]
        self.assertEqual(ev, [("txn", lid)])

    def test_no_match_when_deal_before_gone(self):
        pid = self._prop()
        self._listing(pid, "2026-11-20T00:00:00+00:00")  # 下架晚於成交 → 不配
        self._txn("2026-10-05")
        self.assertEqual(txn.match_txn(self.conn)["matched"], 0)

    def test_no_match_area_out_of_tol(self):
        pid = self._prop(ping=30.0)
        self._listing(pid, "2026-09-20T00:00:00+00:00")
        self._txn("2026-10-05", area_m2=140.0)           # 42.3 坪 ≠ 30 坪 ±10%
        self.assertEqual(txn.match_txn(self.conn)["matched"], 0)

    def test_no_match_floor_far(self):
        pid = self._prop(floor=3)
        self._listing(pid, "2026-09-20T00:00:00+00:00")
        self._txn("2026-10-05", floor="十層")
        self.assertEqual(txn.match_txn(self.conn)["matched"], 0)

    def test_near_query(self):
        self.conn.execute(
            "INSERT INTO txn_record (season,ttype,case_no,ymd,district,lat,lng,raw)"
            " VALUES ('999S1','sale','N1','2026-10-05','中山區',25.0705,121.5205,'{}')")
        self.conn.execute(
            "INSERT INTO txn_record (season,ttype,case_no,ymd,district,lat,lng,raw)"
            " VALUES ('999S1','sale','N2','2026-10-05','中山區',25.20,121.60,'{}')")
        rows = txn.near(self.conn, 25.07, 121.52, km=1.0)
        self.assertEqual([r["case_no"] for r in rows], ["N1"])
        self.assertLess(rows[0]["dist_m"], 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
