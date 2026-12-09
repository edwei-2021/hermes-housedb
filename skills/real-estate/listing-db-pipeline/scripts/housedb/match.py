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

# Ed 2026-12-05 權重定案：坪數、土地、格局、街巷優先；價格中性（>10% 只降信心不影響分數）；
# 照片不比，但封面特徵值「剛好相同」（sha256 或 dHash 完全相同）視為同一標的物的強證據。
WEIGHTS = {"distance": 0.25, "area": 0.30, "floor": 0.10,
           "layout": 0.20, "built_year": 0.10}
PHOTO_EXACT_WEIGHT = 0.35  # 封面特徵值完全相同：強證據，只加分不扣分
PHOTO_DHASH_MAX = 6        # 漢明距離 ≤6 只是「相近」，不計分、只記在明細供人工/AI 參考
ROAD_WEIGHT = 0.20         # 兩邊都沒有座標時，以路段相同代替距離（證據較弱）
LANE_WEIGHT = 0.15         # 同路段時巷/弄相同是強證據；兩邊都有巷弄且不同→直接否決
PRICE_GAP_FLAG = 0.10      # 價格差超過 10%：不影響分數，但該筆重複的信心度減 0.1
CONF_REVIEW_BELOW = 0.90   # 信心度低於此值的 duplicated 記錄標記為建議人工複核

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


import re as _re
_LANE_RE = _re.compile(r"(\d+巷|\d+弄)")


def _lane(l: dict) -> str | None:
    """從地址取最小的巷/弄層級，例如『復興北路662巷12弄3號』→『662巷12弄』。"""
    addr = l.get("address") or ""
    parts = _LANE_RE.findall(addr)
    return "".join(parts) if parts else None


def photo_exact(a: dict, b: dict) -> bool:
    """封面特徵值剛好相同（sha256 或 dHash 完全相同）才算。"""
    pa, pb = a.get("photos") or [], b.get("photos") or []
    return any(sa == sb or (da and da == db_) for sa, da in pa for sb, db_ in pb)


def photo_near(a: dict, b: dict) -> int:
    """dHash 漢明距離 ≤6 的『相近』張數：不計分，只供明細參考。"""
    pa, pb = a.get("photos") or [], b.get("photos") or []
    n = 0
    for sa, da in pa:
        for sb, db_ in pb:
            if sa != sb and da and db_ and hamming(da, db_) <= PHOTO_DHASH_MAX:
                n += 1
    return n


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

    # 位置：座標距離
    dist = min_distance(a, b)
    if dist != float("inf"):
        detail["distance_m"] = round(dist, 1)
        sims["distance"], weights["distance"] = max(0.0, 1 - dist / 100), WEIGHTS["distance"]
    elif a.get("road") and b.get("road"):
        same = a["road"] == b["road"] and (not a.get("district") or not b.get("district")
                                           or a["district"] == b["district"])
        sims["road"], weights["road"] = float(same), ROAD_WEIGHT

    # 街巷層級：同路段時比巷/弄；兩邊都寫了卻不同 → 不同物件，直接否決
    same_road = (a.get("road") and b.get("road") and a["road"] == b["road"]
                 and (not a.get("district") or not b.get("district") or a["district"] == b["district"]))
    if same_road:
        la, lb = _lane(a), _lane(b)
        if la and lb:
            if la != lb:
                return 0.0, {**detail, "veto": f"巷弄不同：{la} vs {lb}"}
            sims["lane"], weights["lane"] = 1.0, LANE_WEIGHT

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

    # 格局（幾房幾廳幾衛）：Ed 指定為優先依據
    layout_parts = []
    if a.get("rooms") is not None and b.get("rooms") is not None:
        diff = abs(a["rooms"] - b["rooms"])
        if diff > 1:
            return 0.0, {**detail, "veto": f"房數差 {diff}"}
        layout_parts.append(1.0 if diff == 0 else 0.3)
        if a["rooms"] != b["rooms"]:
            detail["rooms"] = f"{a['rooms']} vs {b['rooms']}"
    for f in ("halls", "baths"):
        if a.get(f) is not None and b.get(f) is not None:
            layout_parts.append(1.0 if a[f] == b[f] else 0.2)
            if a[f] != b[f]:
                detail[f] = f"{a[f]} vs {b[f]}"
    if layout_parts:
        sims["layout"], weights["layout"] = sum(layout_parts) / len(layout_parts), WEIGHTS["layout"]

    if a.get("built_year") and b.get("built_year"):
        diff = abs(a["built_year"] - b["built_year"])
        if diff > 5:
            return 0.0, {**detail, "veto": f"屋齡差 {diff} 年"}
        sims["built_year"], weights["built_year"] = (1.0 if diff <= 1 else 0.5 if diff <= 3 else 0.0), WEIGHTS["built_year"]

    # 價格：Ed 12-05 決定——不作為相同與否的依據；只差價 >10% 記一筆，寫回時降信心度
    if (a["listing_type"] == b["listing_type"]
            and a.get("latest_price") and b.get("latest_price")):
        r = _rel(a["latest_price"], b["latest_price"])
        detail["price_diff"] = f"{r:.1%}"
        if r > PRICE_GAP_FLAG:
            detail["price_gap"] = round(r, 3)

    # 照片：Ed 12-05 決定——一般不比照片；但封面特徵值「剛好相同」視為強證據（只加分）
    if photo_exact(a, b):
        sims["photo_exact"], weights["photo_exact"] = 1.0, PHOTO_EXACT_WEIGHT
        detail["photo_exact"] = 1
    else:
        near = photo_near(a, b)
        if near:
            detail["photo_near"] = near

    total_w = sum(weights.values())
    if total_w == 0:
        return 0.0, {**detail, "veto": "可比較欄位不足"}
    score = sum(sims[k] * weights[k] for k in sims) / total_w
    # 證據太少（例如只有路段和價格）時，最多只進人工審核，不自動歸併
    if total_w < 0.55:
        score = min(score, AUTO_MERGE - 0.01)
        detail["low_evidence"] = round(total_w, 2)
    if sims.get("photo_exact"):
        # 封面特徵值剛好相同：Ed 認定可逕認相同 → 保底進自動併入區（不受低證據上限限制）
        score = max(score, AUTO_MERGE + 0.03)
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


def direct_decision_note(lid: int, group: set[int], notes: dict, decisions: dict) -> str | None:
    """此刊登與同群任何記錄有直接的人工/AI same 判定時，回傳該判定備註。"""
    for o in group:
        if o == lid:
            continue
        key = (min(lid, o), max(lid, o))
        if decisions.get(key) == 1:
            return notes.get(key, "人工/AI 判定")
    return None


def run(conn: sqlite3.Connection, listings: list[dict], at: str | None = None) -> dict:
    idx = {l["id"]: l for l in listings}
    pairs = candidate_pairs(listings)
    n_pairs = len(pairs)
    scored = {}
    score_detail: dict[tuple[int, int], dict] = {}
    conn.execute("DELETE FROM match_pair")
    rows = []
    for a, b in pairs:
        s, det = score_pair(idx[a], idx[b])
        scored[(a, b)] = s
        score_detail[(a, b)] = det
        rows.append((a, b, s, json.dumps(det, ensure_ascii=False)))
        if len(rows) >= 20_000:          # 分批寫入，避免整批明細同時留在記憶體
            conn.executemany("INSERT INTO match_pair (a, b, score, detail) VALUES (?,?,?,?)", rows)
            rows.clear()
    conn.executemany("INSERT INTO match_pair (a, b, score, detail) VALUES (?,?,?,?)", rows)
    del rows, pairs

    decisions = {(r["a"], r["b"]): r["same"] for r in conn.execute("SELECT * FROM match_decision")}
    decision_notes = {(r["a"], r["b"]): (r["note"] or "人工/AI 判定")
                      for r in conn.execute("SELECT * FROM match_decision")}
    conflicts: list = []
    groups = cluster(listings, scored, decisions, conflicts)

    used_props = set()
    for g in groups:
        cands = sorted((idx[i] for i in g), key=lambda m: m["id"])  # 預設先收錄在前，結果可重現
        pm = lifecycle.pick_primary(cands)  # 主要紀錄與 lifecycle 選 primary 的規則一致（最新刊登為準）
        members = ([pm] + [m for m in cands if m["id"] != pm["id"]]) if pm else cands
        existing = sorted(m["property_id"] for m in members
                          if m.get("property_id") and m["property_id"] not in used_props)
        merged = {f: _vote([m.get(f) for m in members], list(range(len(members))))
                  for f in PROPERTY_FIELDS}
        coord = _consensus_coord(members)
        if coord is None and existing:
            # 成員皆無座標時（如 591 租賃坐標只存在 property 層），
            # 保留既有座標，不得覆寫成 NULL（12-09 dedupe 事故教訓）。
            row = conn.execute(
                "SELECT lat, lng FROM property WHERE id=? AND lat IS NOT NULL",
                (existing[0],)).fetchone()
            coord = (row[0], row[1]) if row else None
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
        # Ed 2026-12-05：去重信心度。主要記錄 NULL；重複記錄取「與同群其他記錄的最高配對分」，
        # 價格差 >10% 扣 0.1；人工/AI 判定 same 的給 0.95。低於 0.90 標 dedup_review=1 建議人工複核。
        confidences: dict[int, float] = {}
        for i, m in enumerate(members):
            if i == 0:
                conn.execute("UPDATE listing SET property_id=?, match_score=?, "
                             "dedup_confidence=NULL, dedup_review=0, dedup_note=NULL WHERE id=?",
                             (pid, None, m["id"]))
                continue
            best, gap = None, False
            for o in g:
                if o == m["id"]:
                    continue
                key = (min(m["id"], o), max(m["id"], o))
                s = scored.get(key)
                if s is not None and (best is None or s > best):
                    best = s
                    gap = bool(score_detail.get(key, {}).get("price_gap"))
            note = None
            jnote = direct_decision_note(m["id"], g, decision_notes, decisions)
            if jnote is not None:
                best = max(best or 0.0, 0.95)
                note = jnote
            if best is None:
                best, note = 0.80, note or "經遞移鏈併入，無直接配對證據"
            if gap:
                best = max(0.0, best - 0.1)
                note = (note + "；" if note else "") + "價格差超過10%，信心度已扣0.1"
            best = round(min(best, 1.0), 2)
            confidences[m["id"]] = best
            conn.execute("UPDATE listing SET property_id=?, match_score=?, "
                         "dedup_confidence=?, dedup_review=?, dedup_note=? WHERE id=?",
                         (pid, best, best, 1 if best < CONF_REVIEW_BELOW else 0, note, m["id"]))
        for other in [o for o in existing[1:] if o]:
            oconf = [confidences[m["id"]] for m in members
                     if m.get("property_id") == other and m["id"] in confidences]
            if oconf:
                conn.execute("UPDATE property SET dedup_confidence=? WHERE id=?",
                             (min(oconf), other))

    # （原本這裡會 DELETE 沒有刊登的標的物；Ed 2026-12-04 軟去重後改為保留：
    #   重複的標的紀錄仍留在庫裡，以 duplicated 指向主要紀錄，下架網址紀錄永不刪除。）
    rebuild_spatial_index(conn)
    # 歸屬確定後，重算每個標的物的主要網址與狀態
    promoted = lifecycle.promote_duplicates(conn, at=at)
    life = lifecycle.refresh(conn, at=at)
    if promoted:
        life["duplicate_promoted"] = promoted
    # 孤兒重複：duplicated 指向主要記錄，但本輪群組沒覆蓋到（主要記錄不在候Pair區）→
    # 沒有本次配對證據，保守給低信心並標人工複核（Ed 2026-12-05 信心度規則收尾）。
    conn.execute("UPDATE listing SET dedup_confidence=COALESCE(match_score, 0.55), "
                 "dedup_review=1, dedup_note=COALESCE(dedup_note, '孤立重複：主要記錄本輪未複核') "
                 "WHERE duplicated<>0 AND dedup_confidence IS NULL")
    conn.commit()
    # 高分但因群組衝突沒合併的配對，也要人工確認（例如缺樓層的刊登到底是哪一戶）
    for a, b in conflicts:
        conn.execute("UPDATE match_pair SET detail = json_set(detail, '$.group_conflict', 1) "
                     "WHERE a=? AND b=?", (a, b))
    conn.commit()
    review = sum(1 for p, s in scored.items() if REVIEW_MIN <= s < AUTO_MERGE and p not in decisions)
    low_conf = conn.execute("SELECT COUNT(*) FROM listing WHERE dedup_review=1").fetchone()[0]
    return {"listings": len(listings), "candidate_pairs": n_pairs,
            "properties": len(groups), "needs_review": review + len(conflicts),
            "low_conf_dups": low_conf, "lifecycle": life}
