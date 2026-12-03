#!/usr/bin/env python3
"""效能與正確率測試：產生模擬刊登，量測入庫、去重、搜尋的時間，並檢查去重結果。

    python3 benchmark.py 10000 50000 100000
    python3 benchmark.py 50000 --coord-ratio 0.6     # 只有 60% 的刊登有座標

模擬資料：房屋集中在台北市約 20 x 15 公里範圍內的若干熱點；25% 的刊登是同一間房屋
在其他平台的重複刊登（座標偏移約 5 公尺、價格 ±3%）。真實資料的雜訊更多，
所以這裡的正確率是上限，主要用來確認效能與演算法沒有退化。
"""
from __future__ import annotations

import argparse
import random
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from housedb import db, match, query  # noqa: E402
from housedb.parsers.base import empty_listing  # noqa: E402

LAT0, LAT1, LNG0, LNG1 = 24.97, 25.13, 121.45, 121.62   # 台北市大致範圍
TYPES = ["公寓", "電梯大樓", "華廈", "透天厝"]


def make_houses(n: int, rng: random.Random) -> list[dict]:
    hotspots = [(rng.uniform(LAT0, LAT1), rng.uniform(LNG0, LNG1)) for _ in range(max(20, n // 500))]
    houses = []
    for i in range(n):
        lat, lng = rng.choice(hotspots)
        floors = rng.randint(4, 20)
        houses.append(dict(
            hid=i, district=f"區{rng.randint(0, 11)}", road=f"路{rng.randint(0, n // 60)}",
            lat=lat + rng.gauss(0, 0.004), lng=lng + rng.gauss(0, 0.004),
            ping=round(rng.uniform(12, 70), 2), floor=rng.randint(1, floors), total=floors,
            rooms=rng.randint(1, 5), year=rng.randint(1970, 2025), type=rng.choice(TYPES),
            price=rng.randint(600, 8000) * 10_000))
    return houses


def run(n: int, coord_ratio: float, seed: int = 1) -> dict:
    rng = random.Random(seed)
    houses = make_houses(int(n * 0.75), rng)
    path = Path(tempfile.mkdtemp()) / "bench.db"
    conn = db.connect(str(path))

    t = time.perf_counter()
    for i in range(n):
        h = houses[i] if i < len(houses) else rng.choice(houses)
        d = empty_listing()
        d.update(source=rng.choice(["591", "sinyi"]), source_id=f"H{h['hid']}_{i}", url=f"u{i}",
                 listing_type="sale", building_ping=h["ping"], floor=h["floor"],
                 total_floors=h["total"], rooms=h["rooms"], built_year=h["year"],
                 building_type=h["type"], city="台北市", district=h["district"], road=h["road"],
                 price=int(h["price"] * rng.uniform(0.97, 1.03)))
        if rng.random() < coord_ratio:
            d["coords"] = [(h["lat"] + rng.gauss(0, 0.00004), h["lng"] + rng.gauss(0, 0.00004))]
        db.upsert_listing(conn, d, "2026-12-03T00:00:00+00:00", None)
    conn.commit()
    t_ingest = time.perf_counter() - t

    t = time.perf_counter()
    listings = db.load_listings(conn)
    stats = match.run(conn, listings)
    t_dedupe = time.perf_counter() - t

    # 正確率：同一間真實房屋應該只有一個 property；一個 property 不該混到多間真實房屋
    by_prop, by_house = defaultdict(set), defaultdict(set)
    for sid, pid in conn.execute("SELECT source_id, property_id FROM listing"):
        hid = int(sid[1:].split("_")[0])
        by_prop[pid].add(hid)
        by_house[hid].add(pid)
    false_merge = sum(1 for s in by_prop.values() if len(s) > 1)
    split = sum(1 for s in by_house.values() if len(s) > 1)

    # 搜尋延遲：隨機 50 次半徑 500 公尺，以及 50 次條件搜尋
    t = time.perf_counter()
    for _ in range(50):
        query.search(conn, near=(rng.uniform(LAT0, LAT1), rng.uniform(LNG0, LNG1)), radius_m=500)
    t_near = (time.perf_counter() - t) / 50 * 1000
    t = time.perf_counter()
    for _ in range(50):
        query.search(conn, building_type=rng.choice(TYPES), min_ping=25, max_ping=40,
                     max_price=rng.randint(1500, 4000) * 10_000, min_rooms=2)
    t_filter = (time.perf_counter() - t) / 50 * 1000
    t = time.perf_counter()
    for i in range(50):
        query.search(conn, source="591", source_id=f"H{rng.randrange(len(houses))}_x")
    t_lookup = (time.perf_counter() - t) / 50 * 1000

    size_mb = path.stat().st_size / 1e6
    conn.close()
    try:
        import resource  # 只有 Linux / macOS 有；Windows 回報 0
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_mb = peak / 1e6 if sys.platform == "darwin" else peak / 1e3   # macOS 單位是 bytes，Linux 是 KB
    except ImportError:
        peak_mb = 0
    return dict(n=n, coord_ratio=coord_ratio, ingest=t_ingest, dedupe=t_dedupe,
                pairs=stats["candidate_pairs"], properties=stats["properties"], truth=len(houses),
                false_merge=false_merge, split=split, near_ms=t_near, filter_ms=t_filter,
                lookup_ms=t_lookup, db_mb=size_mb, peak_mb=peak_mb)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sizes", nargs="+", type=int)
    ap.add_argument("--coord-ratio", type=float, default=1.0)
    args = ap.parse_args()
    print(f"{'筆數':>8} {'座標':>5} {'入庫':>7} {'去重':>7} {'候選配對':>10} {'房屋':>8} {'正解':>8} "
          f"{'誤併':>5} {'漏併':>5} {'半徑搜尋':>8} {'條件搜尋':>8} {'DB':>7} {'記憶體峰值':>9}")
    for n in args.sizes:
        r = run(n, args.coord_ratio)
        print(f"{r['n']:>8,} {r['coord_ratio']:>5.0%} {r['ingest']:>6.1f}s {r['dedupe']:>6.1f}s "
              f"{r['pairs']:>10,} {r['properties']:>8,} {r['truth']:>8,} {r['false_merge']:>5} "
              f"{r['split']:>5} {r['near_ms']:>6.1f}ms {r['filter_ms']:>6.1f}ms {r['db_mb']:>5.0f}MB "
              f"{r['peak_mb']:>7.0f}MB",
              flush=True)


if __name__ == "__main__":
    main()
