"""去重：blocking → 逐對計分 → 帶限制的 union-find 分群 → 寫回 property。"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict

from . import lifecycle
from .db import now, rebuild_spatial_index
from .store import hamming
from .normalize import haversine_m

AUTO_MERGE = 0.85      # 高於此分數自動歸併
REVIEW_MIN = 0.60      # 介於 REVIEW_MIN 與 AUTO_MERGE 之間進人工審核
BLOCK_RADIUS_M = 150   # blocking 半徑
GRID = 0.002           # 約 200 公尺的網格，用來快速找鄰近候選

WEIGHTS = {"distance": 0.30, "area": 0.25, "floor": 0.15,
           "rooms": 0.10, "built_year": 0.10, "price": 0.10}
PHOTO_WEIGHT = 0.30    # 兩個頁面有相同照片：很強的「同一個標的物」證據（只加分、不扣分）
PHOTO_DHASH_MAX = 6    # 感知雜湊的漢明距離在此以內，視為同一張照片（重新壓縮、縮放過）
ROAD_WEIGHT = 0.15     # 兩邊都沒有座標時，以路段相同代替距離（證據較弱）

# 這些型態在不同平台常被混用，視為相容
COMPATIBLE_TYPES = [{"電梯大樓", "華廈"}, {"公寓"}, {"透天厝", "別墅"}, {"套房"}]
SOURCE_PRIORITY = ["sinyi", "591"]  # 合併 property 屬性時，平手以資料較完整的來源為準


# ------------------------------------------------------------------ blocking

AREA_VETO = 0.03       # 坪數相對差超過此值直接否決；blocking 也用同一個門檻提早排除


def candidate_pairs(listings: list[dict]) -> set[tuple[int, int]]:
    """產生需要計分的配對。

    - 有座標的刊登：只和 BLOCK_RADIUS_M 內的刊登配對（網格加速）。
    - 缺座標的刊登：退而和同區同路段的所有刊登配對。
      兩邊都有座標時不走路段規則，否則大馬路上的刊登會兩兩配對，數量隨資料量平方成長。
    - 坪數差超過 AREA_VETO 的配對計分時一定被否決，這裡就先排除，不產生候選。
    """
    idx = {l["id"]: l for l in listings}
    areas = {l["id"]: _areas(l) for l in listings}
    by_cell: dict[tuple, list[int]] = defaultdict(list)
    by_road: dict[tuple, list[int]] = defaultdict(list)
    for l in listings:
        for lat, lng in l["coords"]:
            by_cell[(int(lat / GRID), int(lng / GRID))].append(l["id"])
        if l.get("road"):
            by_road[(l.get("district"), l["road"])].append(l["id"])

    def area_ok(a: int, b: int) -> bool:
        best = _best_area(areas[a], areas[b])
        return best is None or best[0] <= AREA_VETO

    pairs: set[tuple[int, int]] = set()
    for (ci, cj), ids in by_cell.items():
        neigh = {b for di in (-1, 0, 1) for dj in (-1, 0, 1)
                 for b in by_cell.get((ci + di, cj + dj), ())}
        for a in set(ids):
            for b in neigh:
                if a < b and (a, b) not in pairs and area_ok(a, b) \
                        and min_distance(idx[a], idx[b]) <= BLOCK_RADIUS_M:
                    pairs.add((a, b))
    for ids in by_road.values():
        ids = sorted(set(ids))
        no_coords = [i for i in ids if not idx[i]["coords"]]
        for a in no_coords:
            for b in ids:
                if a != b and area_ok(a, b):
                    pairs.add((min(a, b), max(a, b)))
    return pairs


def min_distance(a: dict, b: dict) -> float:
    """座標可能有多組候選（例如 591 同頁有兩個地圖），取最近的一對。"""
    if not a["coords"] or not b["coords"]:
        return float("inf")
    return min(haversine_m(p, q) for p in a["coords"] for q in b["coords"])


# ------------------------------------------------------------------ scoring

def _rel(x: float, y: float) -> float:
    return abs(x - y) / max(abs(x), abs(y), 1e-9)


def _areas(l: dict) -> dict:
    out = {}
    if l.get("kind") == "土地":
        # 土地只比地坪
        return {"land": l["land_ping"]} if l.get("land_ping") else {}
    if l.get("building_ping"):
        out["building"] = l["building_ping"]
    if l.get("main_ping") and l.get("balcony_ping"):
        out["main_balcony"] = round(l["main_ping"] + l["balcony_ping"], 2)
    if l.get("main_ping"):
        out["main"] = l["main_ping"]
    return out


_AREA_KIND_PAIRS = [("building", "building"), ("main_balcony", "main_balcony"), ("main", "main"),
                    ("building", "main_balcony"), ("main_balcony", "building"), ("land", "land")]


def shared_photos(a: dict, b: dict) -> int:
    """兩個頁面共有幾張照片：內容雜湊相同，或感知雜湊相近。"""
    pa, pb = a.get("photos") or [], b.get("photos") or []
    if not pa or not pb:
        return 0
    sha_b = {s for s, _ in pb}
    n = 0
    for sha, dh in pa:
        if sha in sha_b:
            n += 1
        elif dh and any(db_ and hamming(dh, db_) <= PHOTO_DHASH_MAX for _, db_ in pb):
            n += 1
    return n


def _best_area(aa: dict, ba: dict):
    """回傳相對差最小的坪數比對 (相對差, a 的種類, b 的種類)；沒有可比的坪數時回傳 None。"""
    best = None
    for ka, kb in _AREA_KIND_PAIRS:
        if ka in aa and kb in ba:
            r = _rel(aa[ka], ba[kb])
            if best is None or r < best[0]:
                best = (r, ka, kb)
    return best


def _types_compatible(a: str | None, b: str | None) -> bool:
    if not a or not b or a == b:
        return True
    return any(a in g and b in g for g in COMPATIBLE_TYPES)


def score_pair(a: dict, b: dict) -> tuple[float, dict]:
    """回傳 (分數, 明細)。分數 0 代表被硬性條件否決。"""
    sims: dict[str, float] = {}
    weights: dict[str, float] = {}
    detail: dict = {}

    if a.get("kind") and b.get("kind") and a["kind"] != b["kind"]:
        return 0.0, {"veto": f"標的類型不同：{a['kind']} vs {b['kind']}"}
    if not _types_compatible(a.get("building_type"), b.get("building_type")):
        return 0.0, {"veto": f"型態不同：{a.get('building_type')} vs {b.get('building_type')}"}

    # 位置
    dist = min_distance(a, b)
    if dist != float("inf"):
        detail["distance_m"] = round(dist, 1)
        sims["distance"], weights["distance"] = max(0.0, 1 - dist / 100), WEIGHTS["distance"]
    elif a.get("road") and b.get("road"):
        same = a["road"] == b["road"] and (not a.get("district") or not b.get("district")
                                           or a["district"] == b["district"])
        sims["road"], weights["road"] = float(same), ROAD_WEIGHT

    # 坪數：同類型優先比；591 的「建坪」和信義的「主+陽」對公寓來說通常是同一個數字
    aa, ba = _areas(a), _areas(b)
    best = _best_area(aa, ba)
    if best:
        r, ka, kb = best
        detail["area"] = f"{ka}={aa[ka]} vs {kb}={ba[kb]}"
        if r > AREA_VETO:
            return 0.0, {**detail, "veto": f"坪數差 {r:.1%}"}
        sims["area"], weights["area"] = max(0.0, 1 - max(0.0, r - 0.002) / 0.028), WEIGHTS["area"]

    # 樓層：同棟不同戶最容易誤判，樓層不同直接否決
    if a.get("floor") is not None and b.get("floor") is not None:
        if a["floor"] != b["floor"]:
            return 0.0, {**detail, "veto": f"樓層不同：{a['floor']} vs {b['floor']}"}
        same_total = (a.get("total_floors") is None or b.get("total_floors") is None
                      or a["total_floors"] == b["total_floors"])
        sims["floor"], weights["floor"] = (1.0 if same_total else 0.5), WEIGHTS["floor"]

    if a.get("rooms") is not None and b.get("rooms") is not None:
        diff = abs(a["rooms"] - b["rooms"])
        if diff > 1:
            return 0.0, {**detail, "veto": f"房數差 {diff}"}
        sims["rooms"], weights["rooms"] = (1.0 if diff == 0 else 0.3), WEIGHTS["rooms"]

    if a.get("built_year") and b.get("built_year"):
        diff = abs(a["built_year"] - b["built_year"])
        if diff > 5:
            return 0.0, {**detail, "veto": f"屋齡差 {diff} 年"}
        sims["built_year"], weights["built_year"] = (1.0 if diff <= 1 else 0.5 if diff <= 3 else 0.0), WEIGHTS["built_year"]

    # 價格權重低：同一間不同仲介開價常不同，也會降價；出售和出租之間不比價格
    if (a["listing_type"] == b["listing_type"]
            and a.get("latest_price") and b.get("latest_price")):
        r = _rel(a["latest_price"], b["latest_price"])
        detail["price_diff"] = f"{r:.1%}"
        sims["price"], weights["price"] = max(0.0, 1 - r / 0.15), WEIGHTS["price"]

    # 照片：Ed 12-04 決定——比對不使用照片（只留一張封面照給人看，不參與分數）

    total_w = sum(weights.values())
    if total_w == 0:
        return 0.0, {**detail, "veto": "可比較欄位不足"}
    score = sum(sims[k] * weights[k] for k in sims) / total_w
    # 證據太少（例如只有路段和價格）時，最多只進人工審核，不自動歸併
    if total_w < 0.55:
        score = min(score, AUTO_MERGE - 0.01)
        detail["low_evidence"] = round(total_w, 2)
    detail["sims"] = {k: round(v, 3) for k, v in sims.items()}
    return round(score, 4), detail


# ------------------------------------------------------------------ clustering

class UnionFind:
    def __init__(self, ids):
        self.parent = {i: i for i in ids}
        self.members = {i: {i} for i in ids}

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.members[ra] |= self.members.pop(rb)


def cluster(listings: list[dict], scored: dict[tuple[int, int], float],
            decisions: dict[tuple[int, int], int], conflicts: list | None = None) -> list[set[int]]:
    """依分數由高到低合併。合併前檢查兩群之間是否有任何一對互相衝突：
    人工判定為不同，或屬性硬性否決（例如樓層不同）。
    這是為了擋住遞移誤併：A 缺樓層資料，A≈B(4F)、A≈C(3F)，但 B 和 C 不可能是同一間。"""
    uf = UnionFind([l["id"] for l in listings])
    idx = {l["id"]: l for l in listings}
    cannot = {p for p, same in decisions.items() if same == 0}
    must = {p for p, same in decisions.items() if same == 1}
    veto_cache: dict[tuple[int, int], bool] = {}

    def conflict(x, y):
        p = (min(x, y), max(x, y))
        if p in cannot:
            return True
        if p in must:
            return False
        if p not in veto_cache:
            s, det = score_pair(idx[p[0]], idx[p[1]])
            veto_cache[p] = "veto" in det
        return veto_cache[p]

    def blocked(ra, rb):
        return any(conflict(x, y) for x in uf.members[ra] for y in uf.members[rb])

    links = [(1.0, p) for p, same in decisions.items() if same == 1]
    links += [(s, p) for p, s in scored.items() if s >= AUTO_MERGE and p not in decisions]
    for _, (a, b) in sorted(links, reverse=True):
        if a not in uf.parent or b not in uf.parent:
            continue
        ra, rb = uf.find(a), uf.find(b)
        if ra == rb:
            continue
        if blocked(ra, rb):
            if conflicts is not None:
                conflicts.append((a, b))
        else:
            uf.union(a, b)
    return list(uf.members.values())


def _vote(values: list, order: list) -> object:
    vals = [(v, o) for v, o in zip(values, order) if v is not None]
    if not vals:
        return None
    counts = Counter(v for v, _ in vals)
    top = max(counts.values())
    for v, _ in sorted(vals, key=lambda t: t[1]):
        if counts[v] == top:
            return v


def _consensus_coord(members: list[dict]):
    cands = [(c, m) for m in members for c in m["coords"]]
    if not cands:
        return None
    if len(members) == 1:
        return cands[0][0]
    def cost(item):
        c, owner = item
        return sum(min(haversine_m(c, q) for q in m["coords"])
                   for m in members if m is not owner and m["coords"])
    return min(cands, key=cost)[0]


PROPERTY_FIELDS = ["kind", "city", "district", "road", "building_type", "floor", "total_floors",
                   "built_year", "building_ping", "main_ping", "balcony_ping", "public_ping",
                   "land_ping", "area_basis", "rooms", "halls", "baths"]


def run(conn: sqlite3.Connection, listings: list[dict], at: str | None = None) -> dict:
    idx = {l["id"]: l for l in listings}
    pairs = candidate_pairs(listings)
    n_pairs = len(pairs)
    scored = {}
    conn.execute("DELETE FROM match_pair")
    rows = []
    for a, b in pairs:
        s, det = score_pair(idx[a], idx[b])
        scored[(a, b)] = s
        rows.append((a, b, s, json.dumps(det, ensure_ascii=False)))
        if len(rows) >= 20_000:          # 分批寫入，避免整批明細同時留在記憶體
            conn.executemany("INSERT INTO match_pair (a, b, score, detail) VALUES (?,?,?,?)", rows)
            rows.clear()
    conn.executemany("INSERT INTO match_pair (a, b, score, detail) VALUES (?,?,?,?)", rows)
    del rows, pairs

    decisions = {(r["a"], r["b"]): r["same"] for r in conn.execute("SELECT * FROM match_decision")}
    conflicts: list = []
    groups = cluster(listings, scored, decisions, conflicts)

    used_props = set()
    for g in groups:
        members = sorted((idx[i] for i in g),
                         key=lambda m: SOURCE_PRIORITY.index(m["source"])
                         if m["source"] in SOURCE_PRIORITY else 99)
        existing = sorted(m["property_id"] for m in members
                          if m.get("property_id") and m["property_id"] not in used_props)
        merged = {f: _vote([m.get(f) for m in members], list(range(len(members))))
                  for f in PROPERTY_FIELDS}
        coord = _consensus_coord(members)
        merged["lat"], merged["lng"] = coord if coord else (None, None)
        merged["updated_at"] = now()
        cols = list(merged)
        if existing:
            pid = existing[0]
            # 多個舊標的物合併：事件紀錄搬到主要紀錄；其餘標的紀錄一律保留不刪，
            # 只標記 duplicated 指向主要紀錄（Ed 2026-12-04 軟去重）。
            for other in existing[1:]:
                conn.execute("UPDATE property_event SET property_id=? WHERE property_id=?", (pid, other))
                conn.execute("UPDATE property SET duplicated=? WHERE id=?", (pid, other))
            conn.execute(f"UPDATE property SET {', '.join(c + '=?' for c in cols)} WHERE id=?",
                         [merged[c] for c in cols] + [pid])
            conn.execute("UPDATE property SET duplicated=0 WHERE id=?", (pid,))
        else:
            pid = conn.execute(
                f"INSERT INTO property ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [merged[c] for c in cols]).lastrowid
        used_props.add(pid)
        for m in members:
            best = max((scored.get((min(m["id"], o), max(m["id"], o)), 0.0)
                        for o in g if o != m["id"]), default=None)
            conn.execute("UPDATE listing SET property_id=?, match_score=? WHERE id=?",
                         (pid, best, m["id"]))

    # （原本這裡會 DELETE 沒有刊登的標的物；Ed 2026-12-04 軟去重後改為保留：
    #   重複的標的紀錄仍留在庫裡，以 duplicated 指向主要紀錄，下架網址紀錄永不刪除。）
    rebuild_spatial_index(conn)
    # 歸屬確定後，重算每個標的物的主要網址與狀態
    promoted = lifecycle.promote_duplicates(conn, at=at)
    life = lifecycle.refresh(conn, at=at)
    if promoted:
        life["duplicate_promoted"] = promoted
    conn.commit()
    # 高分但因群組衝突沒合併的配對，也要人工確認（例如缺樓層的刊登到底是哪一戶）
    for a, b in conflicts:
        conn.execute("UPDATE match_pair SET detail = json_set(detail, '$.group_conflict', 1) "
                     "WHERE a=? AND b=?", (a, b))
    conn.commit()
    review = sum(1 for p, s in scored.items() if REVIEW_MIN <= s < AUTO_MERGE and p not in decisions)
    return {"listings": len(listings), "candidate_pairs": n_pairs,
            "properties": len(groups), "needs_review": review + len(conflicts), "lifecycle": life}
