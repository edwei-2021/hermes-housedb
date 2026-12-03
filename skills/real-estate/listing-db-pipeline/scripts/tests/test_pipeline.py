import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, match, normalize as N, parsers

# 範例 snapshot 放在 skill 的 examples/fixtures/
FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"

# 去重情境用的 5 個 fixture。明確列出，之後新增其他平台的 fixture 不會影響這裡的斷言
DEDUP_SET = ["591_20810925.json", "sinyi_6128CP.json", "synthetic_591_neighbor.json",
             "synthetic_591_rent.json", "synthetic_sinyi_3F.json"]


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- normalize

@pytest.mark.parametrize("s,exp", [("2,088萬", 20_880_000), ("32,000元/月", 32_000),
                                   ("1.2億", 120_000_000), ("２０８８萬", 20_880_000)])
def test_to_yuan(s, exp):
    assert N.to_yuan(s) == exp


@pytest.mark.parametrize("s,exp", [("4樓/4樓", (4, 4)), ("4F/5F", (4, 5)),
                                   ("B1/12", (-1, 12)), ("整棟/3", (None, 3))])
def test_parse_floor(s, exp):
    assert N.parse_floor(s) == exp


def test_address():
    assert N.normalize_address("臺北市中山區合江街") == {
        "city": "台北市", "district": "中山區", "road": "合江街"}
    assert N.normalize_address("台北市松山區南京東路四段102號")["road"] == "南京東路四段"


# ---------------------------------------------------------------- parsers

def test_parse_591_falls_back_to_meta():
    d = parsers.parse(load("591_20810925.json"))
    assert d["source_id"] == "20810925" and d["listing_type"] == "sale"
    assert d["price"] == 20_880_000          # 頁面是 ${price}，要從 meta 取
    assert d["building_ping"] == 26.39
    assert d["road"] == "合江街" and d["district"] == "中山區"
    assert d["rooms"] == 5                   # 從標題推得
    assert d["building_type"] == "公寓"
    assert len(d["coords"]) == 2 and d["extra"]["coord_ambiguous"]


def test_parse_sinyi():
    d = parsers.parse(load("sinyi_6128CP.json"))
    assert d["source_id"] == "6128CP"
    assert d["price"] == 20_880_000 and d["extra"]["previous_price"] == 22_880_000
    assert (d["main_ping"], d["balcony_ping"], d["land_ping"]) == (20.81, 5.58, 9.15)
    assert (d["floor"], d["total_floors"], d["rooms"], d["baths"]) == (4, 4, 5, 1)
    assert d["built_year"] == 1975
    assert d["coords"] == [(25.058703, 121.539745)]


def test_parse_rent():
    d = parsers.parse(load("synthetic_591_rent.json"))
    assert d["listing_type"] == "rent" and d["price"] == 32_000
    assert d["deposit"] is None and d["extra"]["deposit_text"] == "二個月"


# ---------------------------------------------------------------- end to end

@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "t.db"))
    for name in DEDUP_SET:
        snap = load(name)
        raw = db.save_raw(c, snap)
        db.upsert_listing(c, parsers.parse(snap), snap["fetched_at"], raw)
    c.commit()
    return c


def ids(conn):
    return {f"{r['source']}:{r['source_id']}": r["id"]
            for r in conn.execute("SELECT id, source, source_id FROM listing")}


def prop_of(conn, lid):
    return conn.execute("SELECT property_id FROM listing WHERE id=?", (lid,)).fetchone()[0]


def test_dedupe(conn):
    stats = match.run(conn, db.load_listings(conn))
    i = ids(conn)
    same = prop_of(conn, i["591:20810925"])
    assert prop_of(conn, i["sinyi:6128CP"]) == same          # 跨平台同一間
    assert prop_of(conn, i["591:99999901"]) == same          # 同一間的出租刊登
    assert prop_of(conn, i["sinyi:TEST3F"]) != same          # 同棟不同樓層
    assert prop_of(conn, i["591:99999902"]) != same          # 隔壁棟
    assert stats["properties"] == 3

    p = dict(conn.execute("SELECT * FROM property WHERE id=?", (same,)).fetchone())
    # 591 的門市座標應被排除，採用與其他刊登一致的那組
    assert N.haversine_m((p["lat"], p["lng"]), (25.058703, 121.539745)) < 10
    assert (p["floor"], p["main_ping"], p["built_year"]) == (4, 20.81, 1975)


def test_vetoes(conn):
    i = ids(conn)
    L = {l["id"]: l for l in db.load_listings(conn)}
    s, det = match.score_pair(L[i["sinyi:6128CP"]], L[i["sinyi:TEST3F"]])
    assert s == 0 and "樓層" in det["veto"]
    s, det = match.score_pair(L[i["591:20810925"]], L[i["591:99999902"]])
    assert s == 0 and "坪數" in det["veto"]


def test_manual_decision_overrides(conn):
    i = ids(conn)
    a, b = sorted((i["591:20810925"], i["sinyi:6128CP"]))
    conn.execute("INSERT INTO match_decision (a, b, same) VALUES (?,?,0)", (a, b))
    match.run(conn, db.load_listings(conn))
    assert prop_of(conn, a) != prop_of(conn, b)


def test_property_id_stable_across_runs(conn):
    match.run(conn, db.load_listings(conn))
    before = {r[0]: r[1] for r in conn.execute("SELECT id, property_id FROM listing")}
    match.run(conn, db.load_listings(conn))
    after = {r[0]: r[1] for r in conn.execute("SELECT id, property_id FROM listing")}
    assert before == after


# ---------------------------------------------------------------- CLI（agent 使用的介面）

def run_cli(capsys, *argv):
    from housedb.cli import main
    code = main(list(argv))
    return code, capsys.readouterr().out


def test_cli_json_end_to_end(tmp_path, capsys):
    dbp = str(tmp_path / "c.db")
    files = [str(FIX / n) for n in DEDUP_SET]
    code, out = run_cli(capsys, "--db", dbp, "--json", "ingest", *files)
    assert code == 0 and len(json.loads(out)["ingested"]) == 5
    code, out = run_cli(capsys, "--db", dbp, "--json", "dedupe")
    assert json.loads(out)["properties"] == 3
    code, out = run_cli(capsys, "--db", dbp, "--json", "review")
    pending = json.loads(out)["pending"]
    assert len(pending) == 1 and pending[0]["detail"]["group_conflict"] == 1
    code, out = run_cli(capsys, "--db", dbp, "--json", "report")
    props = json.loads(out)["properties"]
    biggest = max(props, key=lambda p: len(p["listings"]))
    assert {l["source"] for l in biggest["listings"]} == {"591", "sinyi"}


def test_cli_inspect(capsys):
    code, out = run_cli(capsys, "--json", "--db", ":memory:", "inspect", str(FIX / "591_20810925.json"))
    r = json.loads(out)
    assert r["site"] == "591"
    assert r["label_hits"]["price"]["raw"] == "${price}"   # 讓 agent 看出是未渲染的模板
    assert "floor" in r["missing_key_fields"]


def test_unknown_site_does_not_abort_batch(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"url": "https://example.com/x", "text": ""}), encoding="utf-8")
    code, out = run_cli(capsys, "--db", str(tmp_path / "d.db"), "--json", "ingest",
                        str(bad), str(FIX / "sinyi_6128CP.json"))
    r = json.loads(out)
    assert code == 1 and len(r["ingested"]) == 1 and len(r["failed"]) == 1


def test_registry():
    names = {s.name for s in parsers.SITES}
    assert {"591", "sinyi"} <= names


def test_cli_label_snapshot_decisions(tmp_path, capsys):
    dbp = str(tmp_path / "e.db")
    run_cli(capsys, "--db", dbp, "ingest", *[str(FIX / n) for n in DEDUP_SET])
    run_cli(capsys, "--db", dbp, "dedupe")
    code, out = run_cli(capsys, "--db", dbp, "--json", "label", "1", "5", "different", "--note", "測試")
    assert code == 0
    run_cli(capsys, "--db", dbp, "dedupe")
    code, out = run_cli(capsys, "--db", dbp, "--json", "decisions")
    d = json.loads(out)["decisions"][0]
    assert d["note"] == "測試" and d["score"] > 0.85
    snap = tmp_path / "s.json"
    code, out = run_cli(capsys, "--db", dbp, "--json", "snapshot", "2", "--out", str(snap))
    assert code == 0 and json.loads(snap.read_text(encoding="utf-8"))["url"].endswith("6128CP")
    code, out = run_cli(capsys, "--db", dbp, "--json", "label", "1", "999", "same")
    assert code == 2
