"""第 2 版功能的測試：標的物生命週期、完整資訊保存、彈性屬性、照片、AI 解析、依需求搜尋。"""
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import ai, db, lifecycle, match, parsers, query  # noqa: E402
from housedb.parsers.base import empty_listing, extract_kv  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"
T0 = "2026-12-01T00:00:00+00:00"


@pytest.fixture
def conn(tmp_path):
    return db.connect(str(tmp_path / "v2.db"))


def listing(source, sid, *, lt="sale", price=20_000_000, ping=30.0, floor=5, total=12, rooms=3,
            coords=((25.05, 121.53),), road="民生東路五段", kind="住宅", btype="電梯大樓", posted=None,
            land=None, raw=None, text="", title=None, year=2005):
    d = empty_listing()
    d.update(source=source, source_id=sid, url=f"https://{source}.example/{sid}", listing_type=lt, price=price,
             building_ping=ping, floor=floor, total_floors=total, rooms=rooms, coords=list(coords),
             city="台北市", district="松山區", road=road, kind=kind, building_type=btype, posted_at=posted,
             land_ping=land, raw_attrs=raw or {}, title=title or f"{source} {sid}", built_year=year)
    d["_text"] = text
    return d


def add(conn, d, at=T0):
    raw = db.save_raw(conn, {"url": d["url"], "fetched_at": at, "text": d.get("_text", ""), "html": ""})
    return db.upsert_listing(conn, d, at, raw)


def dedupe(conn, at=None):
    return match.run(conn, db.load_listings(conn), at=at)


def prop(conn, lid):
    return conn.execute("SELECT p.* FROM property p JOIN listing l ON l.property_id=p.id WHERE l.id=?",
                        (lid,)).fetchone()


# ---------------------------------------------------------------- 主要網址與推定成交

def test_primary_is_latest_posted_active_page(conn):
    a = add(conn, listing("591", "A", posted="2026-11-01"))
    b = add(conn, listing("sinyi", "B", posted="2026-11-20"))
    c = add(conn, listing("yc", "C"))                             # 沒有刊登日期 → 用 first_seen
    dedupe(conn)
    p = prop(conn, a)
    assert prop(conn, b)["id"] == prop(conn, c)["id"] == p["id"]
    assert p["primary_listing_id"] == c                          # first_seen 2026-12-01 比 11/20 新
    assert p["sale_status"] == "on_market"
    assert [e["type"] for e in lifecycle.events(conn, p["id"])] == ["listed"]


def test_primary_replaced_when_primary_page_gone(conn):
    a = add(conn, listing("591", "A", posted="2026-11-01"))
    b = add(conn, listing("sinyi", "B", posted="2026-11-20"))
    dedupe(conn)
    pid = prop(conn, a)["id"]
    assert prop(conn, a)["primary_url"].endswith("/B")
    db.mark_gone(conn, b, "2026-12-02T00:00:00+00:00", "HTTP 404")
    lifecycle.refresh(conn, [pid], at="2026-12-02T00:00:00+00:00")
    p = prop(conn, a)
    assert p["primary_listing_id"] == a and p["primary_url"].endswith("/A")
    assert p["sale_status"] == "on_market"                       # 還有頁面在賣
    ev = lifecycle.events(conn, pid, types=["primary_changed"])[0]
    assert ev["detail"]["old_url"].endswith("/B") and ev["detail"]["reason"] == "原主要頁面已下架"


def test_presumed_sold_when_all_pages_gone_then_relisted(conn):
    a = add(conn, listing("591", "A"))
    b = add(conn, listing("sinyi", "B"))
    dedupe(conn)
    pid = prop(conn, a)["id"]
    for lid in (a, b):
        db.mark_gone(conn, lid, "2026-12-03T00:00:00+00:00", "轉址到列表頁")
    lifecycle.refresh(conn, [pid], at="2026-12-03T00:00:00+00:00")
    p = prop(conn, a)
    assert p["sale_status"] == "presumed_sold" and p["status_since"] == "2026-12-03T00:00:00+00:00"
    assert p["primary_url"].endswith(("/A", "/B"))               # 保留最後的主要網址供參考
    sold = lifecycle.events(conn, pid, types=["presumed_sold"])[0]
    assert len(sold["detail"]["pages"]) == 2
    # 同一個標的物出現新的刊登頁面 → 重新上架
    c = add(conn, listing("yc", "C"), at="2026-12-10T00:00:00+00:00")
    dedupe(conn, at="2026-12-10T00:00:00+00:00")
    p = prop(conn, c)
    assert p["id"] == pid and p["sale_status"] == "on_market" and p["primary_listing_id"] == c
    assert lifecycle.events(conn, pid, types=["relisted"])
    # refresh 是冪等的：再跑一次不產生新事件
    n = len(lifecycle.events(conn, pid))
    lifecycle.refresh(conn, [pid])
    assert len(lifecycle.events(conn, pid)) == n


def test_sale_and_rent_status_are_separate(conn):
    s = add(conn, listing("591", "S"))
    r = add(conn, listing("591", "R", lt="rent", price=45_000))
    dedupe(conn)
    db.mark_gone(conn, r, "2026-12-02T00:00:00+00:00", "HTTP 404")
    lifecycle.refresh(conn, [prop(conn, s)["id"]])
    p = prop(conn, s)
    assert (p["sale_status"], p["rent_status"]) == ("on_market", "presumed_rented")
    assert p["primary_listing_id"] == s                          # 有出售頁面時以出售為主


def test_primary_prefers_sale_over_newer_rent(conn):
    s = add(conn, listing("591", "S"), at="2026-11-01T00:00:00+00:00")
    r = add(conn, listing("591", "R", lt="rent", price=45_000), at="2026-12-01T00:00:00+00:00")
    dedupe(conn)
    assert prop(conn, s)["primary_listing_id"] == s
    db.mark_gone(conn, s, "2026-12-02T00:00:00+00:00", "HTTP 404")
    lifecycle.refresh(conn, [prop(conn, s)["id"]])
    p = prop(conn, s)
    assert p["primary_listing_id"] == r and p["sale_status"] == "presumed_sold" and p["rent_status"] == "on_market"


def test_events_follow_merged_property(conn):
    a = add(conn, listing("591", "A", coords=()))
    b = add(conn, listing("sinyi", "B", coords=(), road="其他路"))
    dedupe(conn)
    pa, pb = prop(conn, a)["id"], prop(conn, b)["id"]
    assert pa != pb
    conn.execute("INSERT INTO match_decision (a, b, same, note) VALUES (?,?,1,'測試')", (a, b))
    dedupe(conn)
    merged = prop(conn, a)["id"]
    assert prop(conn, b)["id"] == merged
    assert len(lifecycle.events(conn, merged, types=["listed"])) == 2   # 兩個舊標的物的事件都在


# ---------------------------------------------------------------- 類型、土地、照片

def test_kind_veto_land_vs_house(conn):
    h = add(conn, listing("591", "H"))
    l = add(conn, listing("sinyi", "L", kind="土地", btype="建地", land=30.0, ping=None, floor=None, total=None,
                          rooms=None))
    dedupe(conn)
    assert prop(conn, h)["id"] != prop(conn, l)["id"]
    score, det = match.score_pair(*[x for x in db.load_listings(conn) if x["id"] in (h, l)])
    assert score == 0 and "類型" in det["veto"]


def test_land_listings_match_on_land_area(conn):
    kw = dict(kind="土地", btype="建地", ping=None, floor=None, total=None, rooms=None)
    a = add(conn, listing("591", "L1", land=52.3, **kw))
    b = add(conn, listing("sinyi", "L2", land=52.3, **kw))
    c = add(conn, listing("yc", "L3", land=80.0, **kw))
    dedupe(conn)
    assert prop(conn, a)["id"] == prop(conn, b)["id"] != prop(conn, c)["id"]
    assert prop(conn, a)["kind"] == "土地"


def _jpeg(seed: int, quality: int) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (640, 480), (200, 210, 220))
    d = ImageDraw.Draw(img)
    for i in range(12):
        x = (seed * 37 + i * 53) % 560
        y = (seed * 91 + i * 29) % 400
        d.rectangle([x, y, x + 80, y + 60], fill=((i * 40) % 255, (seed * 50) % 255, (i * 90) % 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def test_photos_cover_only_stored_and_not_compared(conn):
    pytest.importorskip("PIL")
    # 兩個頁面沒有座標、也沒有樓層：只靠路段和坪數，證據不足，只會進審核
    kw = dict(coords=(), floor=None, total=None, rooms=None, year=None)
    a = add(conn, listing("591", "PA", **kw))
    b = add(conn, listing("sinyi", "PB", **kw))
    stats = dedupe(conn)
    assert prop(conn, a)["id"] != prop(conn, b)["id"] and stats["needs_review"] == 1
    # 封面照＋雜湊政策（Ed 12-04）：前 keep 張落盤，其餘只記雜湊；相同內容只存一份
    db.add_photos(conn, a, [{"url": "u1", "data": _jpeg(1, 90), "mime": "image/jpeg"},
                            {"url": "u2", "data": _jpeg(2, 90), "mime": "image/jpeg"}], None)
    db.add_photos(conn, b, [{"url": "v1", "data": _jpeg(1, 60), "mime": "image/jpeg"},
                            {"url": "v2", "data": _jpeg(2, 60), "mime": "image/jpeg"},
                            {"url": "v3", "data": _jpeg(1, 90), "mime": "image/jpeg"}], None)  # 和 a 封面相同
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM photo").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM photo WHERE stored=1").fetchone()[0] == 2   # 兩張封面
    assert len(list((conn.data_dir / "media").rglob("*.jpg"))) == 2
    # 照片政策（Ed 12-05 修訂）：一般不比照片；但封面特徵值「剛好相同」可逕認相同 → 現在會合併
    dedupe(conn)
    assert prop(conn, a)["id"] == prop(conn, b)["id"], "封面特徵值剛好相同：Ed 認定可逕認相同"
    dup = a if conn.execute("SELECT duplicated FROM listing WHERE id=?", (a,)).fetchone()[0] else b
    assert conn.execute("SELECT dedup_confidence FROM listing WHERE id=?", (dup,)).fetchone()[0] is not None, \
        "重複記錄要有去重信心度"
    for r in conn.execute("SELECT detail FROM match_pair").fetchall():
        assert "shared_photos" not in json.loads(r[0])


# ---------------------------------------------------------------- 完整資訊

def test_extract_kv_from_html_and_text():
    html = """<html><body><table><tr><th>管理費</th><td>3,200元/月</td><th>車位</th><td>坡道平面</td></tr></table>
      <dl><dt>使用分區</dt><dd>第三種住宅區</dd></dl><script>var x={{price}}</script></body></html>"""
    text = "建物朝向：坐北朝南\n臨路寬\n8米\n總價\n${price}\n登入\n會員"
    kv = extract_kv({"html": html, "text": text})
    assert kv["管理費"] == "3,200元/月" and kv["車位"] == "坡道平面" and kv["使用分區"] == "第三種住宅區"
    assert kv["建物朝向"] == "坐北朝南" and kv["臨路寬"] == "8米"
    assert "總價" not in kv                                   # 未渲染的模板不收
    assert "登入" not in kv


def test_parse_keeps_all_page_info_and_detects_land(conn):
    snap = {"url": "https://www.sinyi.com.tw/buy/house/7788LD", "fetched_at": T0,
            "meta": {"og:title": "松山區精華建地", "description": "臨路 12 米，方正好規劃"},
            "text": "總價\n6,800萬\n型態\n建地\n地坪\n52.30坪\n使用分區\n第三種住宅區\n臨路寬\n12米\n"
                    "刊登日期\n2026/11/28\n地址\n台北市松山區八德路四段",
            "links": ["https://www.google.com/maps?q=25.0485,121.5600"], "html": ""}
    d = parsers.parse(snap)
    assert (d["kind"], d["building_type"], d["land_ping"]) == ("土地", "建地", 52.3)
    assert d["posted_at"] == "2026-11-28" and d["description"].startswith("臨路")
    assert d["raw_attrs"]["使用分區"] == "第三種住宅區" and d["raw_attrs"]["臨路寬"] == "12米"
    raw = db.save_raw(conn, snap)
    lid = db.upsert_listing(conn, d, T0, raw)
    keys = {a["key"]: a for a in db.listing_attrs(conn, lid)}
    assert keys["臨路寬"]["num"] == 12 and keys["臨路寬"]["source"] == "parser"
    # 原始快照存成壓縮檔，可以完整讀回
    assert db.load_raw(conn, raw)["text"] == snap["text"]
    assert (conn.data_dir / conn.execute("SELECT path FROM raw_page WHERE id=?", (raw,)).fetchone()[0]).exists()


def test_search_by_text_and_attributes(conn):
    a = add(conn, listing("591", "A", raw={"管理費": "2,800元/月", "車位": "坡道平面"},
                          text="全室採光良好，廁所開窗，近捷運南京三民站"))
    b = add(conn, listing("sinyi", "B", coords=((25.07, 121.58),), road="八德路", ping=40,
                          raw={"管理費": "4,500元/月"}, text="景觀戶，可養寵物"))
    dedupe(conn)
    ids = lambda r: {p["property_id"] for p in r["properties"]}  # noqa: E731
    pa, pb = prop(conn, a)["id"], prop(conn, b)["id"]
    assert ids(query.search(conn, text="廁所開窗")) == {pa}              # 3 字以上：全文索引
    assert ids(query.search(conn, text="寵物")) == {pb}                  # 2 字：LIKE
    assert ids(query.search(conn, text=["南京三民 採光"])) == {pa}        # 多個詞都要出現
    assert ids(query.search(conn, attrs=["管理費<=3000"])) == {pa}
    assert ids(query.search(conn, attrs=["管理費>3000"])) == {pb}
    assert ids(query.search(conn, attrs=["車位"])) == {pa}
    assert ids(query.search(conn, attrs=["車位=坡道"])) == {pa}
    # AI 或人工補上的屬性同樣可以搜尋
    db.set_attr(conn, b, "可養寵物", "是", source="ai", model="test", confidence=0.9, evidence="可養寵物")
    assert ids(query.search(conn, attrs=["可養寵物=是"])) == {pb}
    with pytest.raises(ValueError):
        query.search(conn, attrs=["管理費<=很多"])


def test_property_detail_has_everything(conn):
    a = add(conn, listing("591", "A", raw={"車位": "坡道平面"}))
    b = add(conn, listing("sinyi", "B"))
    dedupe(conn)
    assert prop(conn, a)["primary_listing_id"] == b           # 同時間看到時，取較新的一筆
    db.mark_gone(conn, b, "2026-12-02T00:00:00+00:00", "HTTP 404")
    lifecycle.refresh(conn, [prop(conn, a)["id"]], at="2026-12-02T00:00:00+00:00")
    d = query.property_detail(conn, prop(conn, a)["id"])
    urls = {l["url"]: l for l in d["listings"]}
    assert len(urls) == 2 and not urls["https://sinyi.example/B"]["is_active"]
    assert urls["https://591.example/A"]["is_primary"]
    assert d["attributes"][0]["key"] == "車位" and d["listings"][0]["snapshots"]
    assert {e["type"] for e in d["events"]} == {"listed", "primary_changed"}


# ---------------------------------------------------------------- 需求

def test_needs_saved_and_run(conn):
    a = add(conn, listing("591", "A", price=25_000_000), at="2026-11-01T00:00:00+00:00")
    b = add(conn, listing("sinyi", "B", coords=((25.07, 121.58),), road="八德路", ping=40, price=32_000_000),
            at="2026-12-05T00:00:00+00:00")
    dedupe(conn)
    query.need_save(conn, "松山 3 千萬內", {"district": "松山區", "max_price": 30_000_000, "listing_type": "sale"})
    query.need_save(conn, "大坪數", {"min_ping": 35})
    r = query.need_run(conn, "松山 3 千萬內", since="2026-12-01T00:00:00+00:00")
    assert [p["property_id"] for p in r["properties"]] == [prop(conn, a)["id"]] and r["new_count"] == 0
    r = query.need_run(conn, "大坪數", since="2026-12-01T00:00:00+00:00")
    assert r["new_count"] == 1 and r["properties"][0]["is_new"]
    with pytest.raises(ValueError):
        query.need_save(conn, "錯誤", {"color": "red"})


# ---------------------------------------------------------------- AI 重新解析

class _FakeLLM(BaseHTTPRequestHandler):
    reply = {}
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _FakeLLM.seen.append(body)
        out = json.dumps({"model": "fake-model-1", "choices": [{"message": {"content": json.dumps(self.reply,
                                                                                                    ensure_ascii=False)}}]})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_llm(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _FakeLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HOUSEDB_LLM_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    monkeypatch.setenv("HOUSEDB_LLM_MODEL", "fake-model")
    _FakeLLM.seen = []
    yield _FakeLLM
    srv.shutdown()


def test_ai_prepare_contains_page_and_media(conn):
    lid = add(conn, listing("591", "A", text="主臥室有對外窗，廁所開窗，陽台可曬衣"))
    md = ai.prepare(conn, lid, fields=["廁所開窗"])
    assert "主臥室有對外窗" in md and "只找出這些欄位：廁所開窗" in md and "attr set" in md


def test_ai_extract_writes_attributes_with_provenance(conn, fake_llm):
    lid = add(conn, listing("591", "A", text="管理費每月 3,200 元，平面車位，廁所開窗。聯絡王先生 0912-345-678"))
    fake_llm.reply = {"attributes": [
        {"key": "廁所開窗", "value": "是", "evidence": "廁所開窗", "confidence": 0.95},
        {"key": "車位類型", "value": "平面車位", "evidence": "平面車位", "confidence": 0.9},
        {"key": "聯絡電話", "value": "0912-345-678", "evidence": "0912-345-678", "confidence": 1}]}
    r = ai.extract(conn, [lid])
    assert r["processed"] == 1 and not r["errors"]
    attrs = {a["key"]: a for a in db.listing_attrs(conn, lid) if a["source"] == "ai"}
    assert set(attrs) == {"廁所開窗", "車位類型"}                       # 電話被過濾
    assert attrs["廁所開窗"]["model"] == "fake-model-1" and attrs["廁所開窗"]["evidence"] == "廁所開窗"
    assert attrs["廁所開窗"]["raw_page_id"] == db.latest_raw_id(conn, lid)
    assert "管理費每月" in fake_llm.seen[0]["messages"][0]["content"]
    dedupe(conn)
    assert query.search(conn, attrs=["廁所開窗=是"])["total"] == 1
    assert query.search(conn, text="平面車位")["total"] == 1           # AI 屬性也進全文


def test_ai_extract_field_filter_and_bad_json(conn, fake_llm):
    lid = add(conn, listing("591", "A", text="x"))
    fake_llm.reply = {"attributes": [{"key": "車位", "value": "有"}, {"key": "景觀", "value": "河景"}]}
    ai.extract(conn, [lid], fields=["車位"])
    assert {a["key"] for a in db.listing_attrs(conn, lid) if a["source"] == "ai"} == {"車位"}
    fake_llm.reply = {"result": "沒有 attributes"}
    r = ai.extract(conn, [lid])
    assert r["errors"] and "attributes" in r["errors"][0]["error"]


def test_cli_ai_requires_confirmation_and_config(tmp_path, monkeypatch, capsys):
    from housedb import cli
    path = str(tmp_path / "c.db")
    conn = db.connect(path)
    ids = [add(conn, listing("591", f"N{i}", coords=((25.05 + i * 0.01, 121.53),))) for i in range(25)]
    conn.commit()
    monkeypatch.delenv("HOUSEDB_LLM_BASE_URL", raising=False)
    assert cli.main(["--db", path, "ai", "extract", "--listing", str(ids[0])]) == 2
    assert "HOUSEDB_LLM_BASE_URL" in capsys.readouterr().out
    monkeypatch.setenv("HOUSEDB_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("HOUSEDB_LLM_MODEL", "m")
    assert cli.main(["--db", path, "ai", "extract", "--missing", "車位", "--limit", "25"]) == 2
    assert "--yes" in capsys.readouterr().out


# ---------------------------------------------------------------- CLI

def test_cli_v2_end_to_end(tmp_path, capsys):
    from housedb import cli
    path = str(tmp_path / "e.db")
    run = lambda *a: (cli.main(["--db", path, "--json", *a]), json.loads(capsys.readouterr().out))  # noqa: E731
    code, out = run("ingest", *[str(FIX / n) for n in ["591_20810925.json", "sinyi_6128CP.json"]])
    assert code == 0 and all(x["raw_attrs"] > 3 for x in out["ingested"])
    code, out = run("dedupe")
    assert out["properties"] == 1
    code, out = run("search", "--url", "https://www.sinyi.com.tw/buy/house/6128CP")
    p = out["properties"][0]
    assert p["sale_status"] == "on_market" and p["primary_url"] and len(p["listings"]) == 2
    code, out = run("show", str(p["property_id"]))
    assert len(out["listings"]) == 2 and out["attributes"]
    code, out = run("attr", "set", "2", "主臥開窗", "是", "--evidence", "看照片確認")
    code, out = run("search", "--attr", "主臥開窗=是")
    assert out["total"] == 1
    code, out = run("need", "add", "合江街", "--road", "合江", "--max-price", "2100")
    assert out["args"] == {"road": "合江", "max_price": 21_000_000}
    code, out = run("need", "run", "合江街", "--since-hours", "1000000")
    assert out["total"] == 1
    code, out = run("events", "--property", str(p["property_id"]))
    assert out["events"][0]["type"] == "listed"
    code, out = run("reparse")
    assert out["reparsed"] == 2 and not out["failed"]


def test_v1_database_gives_clear_error(tmp_path, capsys):
    import sqlite3
    from housedb import cli
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE raw_page (id INTEGER PRIMARY KEY, url TEXT, fetched_at TEXT, snapshot TEXT)")
    c.commit(); c.close()
    assert cli.main(["--db", str(old), "report"]) == 2
    assert "第 1 版" in capsys.readouterr().out
    # inspect 不需要資料庫，即使 --db 指向舊檔也能用
    assert cli.main(["--db", str(old), "inspect", str(FIX / "sinyi_6128CP.json")]) == 0

def test_multi_district_search(conn):
    from housedb import query as q
    ids = {}
    for dist in ("中山區", "松山區", "大安區"):
        cur = conn.execute("insert into property(city,district) values(?,?)",
                           ("台北市", dist))
        pid = cur.lastrowid
        ids[dist] = pid
        conn.execute("""insert into listing(property_id,source,source_id,url,listing_type,is_active,attrs)
                        values(?,?,?,?,?,1,'{}')""",
                     (pid, "t1", f"x{pid}", f"https://t1.example/{pid}", "sale"))
    conn.commit()
    a = {r["property_id"] for r in q.search(conn, district="中山區,松山區", status="any")["properties"]}
    b = {r["property_id"] for r in q.search(conn, district="中山區、松山區", status="any")["properties"]}
    assert a == b == {ids["中山區"], ids["松山區"]}
    assert q.search(conn, district="中山區", status="any")["total"] == 1
