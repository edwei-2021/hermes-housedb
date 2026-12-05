"""所有平台 parser 共用的工具與註冊機制。

新增平台：在 parsers/ 下新增一個模組，定義 LABELS 與 parse 函式，
並用 @register(...) 註冊。parsers/__init__.py 會自動載入同目錄的所有模組。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from datetime import datetime
from typing import Any, Callable, Iterable

from .. import normalize as N

LISTING_FIELDS = [
    "source", "source_id", "url", "listing_type", "title", "price", "unit_price",
    "deposit", "building_ping", "main_ping", "balcony_ping", "public_ping",
    "land_ping", "area_basis",
    "rooms", "halls", "baths", "floor", "total_floors", "built_year",
    "building_type", "usage", "parking", "city", "district", "road", "coords",
    "agency", "extra", "kind", "posted_at", "description", "raw_attrs",
]

# 去重最依賴的欄位；inspect 會列出缺少哪些
KEY_FIELDS = ["price", "building_ping", "floor", "total_floors", "rooms",
              "built_year", "building_type", "road", "coords"]

# LABELS 對照表可用的鍵。fill_common 依此填欄位
LABEL_KEYS = ["price", "unit_price", "rent", "deposit", "building_ping", "main_ping",
              "balcony_ping", "public_ping", "public_ratio", "land_ping", "layout", "floor", "age",
              "building_type", "usage", "parking", "address"]


@dataclass
class Site:
    name: str
    match: Callable[[str], bool]
    parse: Callable[[dict], dict]
    labels: dict
    detail_re: re.Pattern | None = None   # 物件頁網址格式；從列表頁找物件連結時使用


SITES: list[Site] = []


def register(name: str, match: Callable[[str], bool], labels: dict, detail_re: str | None = None):
    """裝飾器：註冊一個平台的 parser。

    detail_re：物件頁網址的 regex（從開頭比對，不含查詢參數）。有提供時，
    crawl 可以從這個平台的列表頁自動找出物件連結。"""
    unknown = set(labels) - set(LABEL_KEYS)
    if unknown:
        raise ValueError(f"{name} 的 LABELS 有未知的鍵：{unknown}")

    def deco(fn):
        SITES.append(Site(name, match, fn, labels, re.compile(detail_re) if detail_re else None))
        return fn
    return deco


def empty_listing() -> dict:
    d = {k: None for k in LISTING_FIELDS}
    d["coords"] = []
    d["extra"] = {}
    d["raw_attrs"] = {}
    return d


# ------------------------------------------------------------------ 通用「標籤：值」抽取

MAX_KV = 300
# 常見的房地產欄位名稱：遇到這些標籤時，下一行一律視為值（即使值本身也是純中文，例如「第三種住宅區」）
KNOWN_LABELS = {
    "總價", "售價", "單價", "租金", "月租", "押金", "管理費", "車位", "車位價格", "車位類型",
    "建坪", "權狀坪數", "主建物", "附屬建物", "陽台", "公設", "公設比", "共有部分", "地坪", "土地坪數",
    "格局", "樓層", "屋齡", "型態", "類型", "用途", "法定用途", "謄本用途", "現況", "裝潢程度",
    "建物朝向", "大門朝向", "落地窗朝向", "朝向", "座向", "建物結構", "外牆建材", "該層戶數", "警衛管理",
    "使用分區", "地目", "臨路寬", "面寬", "縱深", "容積率", "建蔽率", "社區", "社區名稱", "學區",
    "地址", "刊登日期", "更新日期", "上架日期", "最短租期", "可養寵物", "可開伙", "身分要求", "性別要求",
    "家具", "設備", "電梯", "帶租約", "邊間", "暗房", "加蓋",
}
_LABEL_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z/／()（）·・]{2,10}$")
_SKIP_LABELS = {"登入", "註冊", "首頁", "搜尋", "分享", "收藏", "列印", "更多", "返回", "關閉"}


class _KVParser(HTMLParser):
    """從 HTML 的表格（th/td）與定義清單（dt/dd）取出成對的標籤與值。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pairs: list[tuple[str, str]] = []
        self._stack: list[str] = []
        self._buf: list[str] = []
        self._row: list[tuple[str, str]] = []
        self._dt: str | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag in ("th", "td", "dt", "dd"):
            self._buf = []
            self._stack.append(tag)
        if tag == "tr":
            self._row = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        if tag in ("th", "td", "dt", "dd") and self._stack:
            self._stack.pop()
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if tag in ("th", "td"):
                self._row.append((tag, text))
            elif tag == "dt":
                self._dt = text
            elif tag == "dd" and self._dt:
                self.pairs.append((self._dt, text))
                self._dt = None
        if tag == "tr" and len(self._row) >= 2:
            cells = self._row
            for i in range(0, len(cells) - 1, 2):      # th td th td … 的排法
                self.pairs.append((cells[i][1], cells[i + 1][1]))

    def handle_data(self, data):
        if self._stack and not self._skip:
            self._buf.append(data)


def extract_kv(snap: dict) -> dict:
    """取出頁面上所有看得出來的「標籤：值」，原樣保存，不做判斷。

    來源：HTML 表格與定義清單、文字中的「標籤：值」、以及「標籤」下一行是「值」的排版。
    同一個標籤出現多次時保留第一個（頁面主要資訊通常在前面）。
    值是空白的或只有標點（例如「公設比：」接到下一行分隔符）時丟棄。
    """
    pairs: list[tuple[str, str]] = []
    html = snap.get("html") or ""
    if html:
        kp = _KVParser()
        try:
            kp.feed(html)
        except Exception:
            pass
        pairs += kp.pairs
    lines = [l.strip() for l in N.clean(snap.get("text") or "").split("\n")]
    lines = [l for l in lines if l]
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^([^：:]{2,12})[：:]\s*(.{1,200})$", line)
        if m:
            pairs.append((m.group(1), m.group(2)))
            i += 1
            continue
        if i + 1 < len(lines) and _LABEL_RE.match(line):
            nxt = lines[i + 1]
            known = line in KNOWN_LABELS and nxt not in KNOWN_LABELS
            # 不認識的標籤：下一行不能也像標籤，除非含有數字（例如「樓層」→「4樓/4樓」）；避免把選單當成欄位
            loose = not _LABEL_RE.match(nxt) or re.search(r"\d", nxt)
            if len(nxt) <= 80 and nxt != line and (known or loose):
                pairs.append((line, nxt))
                i += 2          # 值那一行不再當成標籤
                continue
        i += 1
    out: dict[str, str] = {}
    for k, v in pairs:
        k = re.sub(r"\s+", "", k).strip("：:")
        v = v.strip()[:300]
        if not k or not v or not v.strip("：:—－-/|｜ 　") or len(k) > 20 or k in _SKIP_LABELS or v in ("--", "-") or k in out:
            continue
        if "${" in v or "{{" in v:      # 未渲染的模板
            continue
        out[k] = v
        if len(out) >= MAX_KV:
            break
    return out


def field(text: str, labels: Iterable[str], pattern: str = r"[^\n]+") -> str | None:
    """在渲染文字中找「標籤 + 值」。值可以和標籤同一行，或在下一行。
    標籤前面必須是行首或空白，避免「樓層」誤中「總樓層」。"""
    hit = field_with_label(text, labels, pattern)
    return hit[1] if hit else None


def field_with_label(text: str, labels: Iterable[str], pattern: str = r"[^\n]+"):
    for label in labels:
        rx = re.compile(
            r"(?:^|\n|\s)" + re.escape(label) + r"\s*[:：]?[ \t]*\n?[ \t]*(" + pattern + ")"
        )
        m = rx.search(text)
        if m:
            v = m.group(1).strip()
            if v and v not in {"--", "-", "無資料"}:
                return label, v
    return None


def _iter_json(obj: Any, path: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_json(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_json(v, f"{path}[{i}]")
    else:
        yield path, obj


def coords_from_xhr(xhr: list[dict]) -> list[tuple[float, float]]:
    """在 XHR JSON 裡找成對的 lat/lng 鍵。平台 API 格式未知時的通用退路。"""
    out = []
    for r in xhr or []:
        try:
            body = r["body"] if isinstance(r["body"], (dict, list)) else json.loads(r["body"])
        except (ValueError, TypeError, KeyError):
            continue
        flat = dict(_iter_json(body))
        for p, v in flat.items():
            if re.search(r"\.(lat|latitude)$", p, re.I):
                base = p.rsplit(".", 1)[0]
                for lk in ("lng", "lon", "longitude"):
                    lng = flat.get(f"{base}.{lk}")
                    if lng is None:
                        continue
                    try:
                        c = (float(v), float(lng))
                    except (TypeError, ValueError):
                        continue
                    if N.valid_tw_coord(*c):
                        out.append(c)
    return out


def collect_coords(snap: dict) -> list[tuple[float, float]]:
    seen, out = set(), []
    urls = list(snap.get("iframes", [])) + list(snap.get("links", []))
    cands = [N.coords_from_url(u) for u in urls] + coords_from_xhr(snap.get("xhr", []))
    for c in cands:
        if c and (round(c[0], 6), round(c[1], 6)) not in seen:
            seen.add((round(c[0], 6), round(c[1], 6)))
            out.append(c)
    return out


def ref_year(snap: dict) -> int:
    try:
        return datetime.fromisoformat(snap["fetched_at"]).year
    except (KeyError, ValueError):
        return datetime.now().year


def fill_common(d: dict, text: str, labels: dict, snap: dict) -> None:
    """依照 LABELS 對照表填入共通欄位。"""
    g = lambda key: field(text, labels.get(key, []))  # noqa: E731
    if d["listing_type"] == "rent":
        d["price"] = N.to_yuan(g("rent"))
        dep = g("deposit")
        if dep and "月" not in dep:
            d["deposit"] = N.to_yuan(dep)
        elif dep:
            d["extra"]["deposit_text"] = dep          # 例如「二個月」，保留原文
    else:
        d["price"] = N.to_yuan(g("price"))
        up = g("unit_price")
        d["unit_price"] = N.to_yuan(up) if up else None
    d["building_ping"] = N.to_ping(g("building_ping"))
    # 口徑只看實際命中的標籤：只有來源明確寫「權狀/登記坪數」才算權狀，
    # 「建坪」「坪數」等含糊寫法留 NULL（不猜）。
    hit = field_with_label(text, labels.get("building_ping", []))
    if hit:
        d["area_basis"] = N.area_basis_of(hit[0])
    d["main_ping"] = N.to_ping(g("main_ping"))
    d["balcony_ping"] = N.to_ping(g("balcony_ping"))
    d["public_ping"] = N.to_ping(g("public_ping"))
    # 公設比：頁面直接標示（「公設比：43%」）優先；缺值時推定並另存 *_est 欄
    # （Ed 12-05：推定須標註，來源與公式記 docs/decisions.md，不得冒充直接值）
    d["public_ratio"] = N.to_percent(g("public_ratio"))
    d["public_ratio_est"] = None
    if d["public_ratio"] is None:
        bp = d.get("building_ping")
        pq = d.get("public_ping")
        mp = d.get("main_ping")
        if bp and pq and 0 < pq < bp:
            d["public_ratio_est"] = round(pq / bp, 3)          # 依頁面「共用部分」坪數折算
        elif bp and mp and 0 < mp < bp:
            d["public_ratio_est"] = round((bp - mp) / bp, 3)   # 上限推定：含陽台與牆，偏高
    d["land_ping"] = N.to_ping(g("land_ping"))
    d.update(N.parse_layout(g("layout")))
    d["floor"], d["total_floors"] = N.parse_floor(g("floor"))
    d["built_year"] = N.built_year_from_age(N.to_number(g("age")), ref_year(snap))
    d["building_type"] = N.normalize_building_type(g("building_type"))
    d["usage"] = g("usage")
    # 標的類型只看型態、標題、用途：頁面選單常有「土地」「店面」等字樣，看整頁文字會誤判
    d["kind"] = N.classify_kind(d["building_type"], d.get("title"), d["usage"])
    posted = field(text, ["刊登日期", "上架日期", "刊登時間", "更新日期", "最後更新"])
    d["posted_at"] = N.parse_date(posted)
    meta = snap.get("meta") or {}
    d["description"] = meta.get("description") or meta.get("og:description")
    d["raw_attrs"] = extract_kv(snap)
    # 公設比同步進 listing_attr（中文鍵已在白名單），讓 show 與搜尋看得到；
    # 推定值一律附「（推定）」後綴，不冒充頁面直接值（Ed 12-05）
    if d.get("public_ratio") is not None:
        d["raw_attrs"]["公設比"] = f"{d['public_ratio']:.0%}"
    elif d.get("public_ratio_est") is not None:
        d["raw_attrs"]["公設比"] = f"{d['public_ratio_est']:.0%}（推定）"
    d["_text"] = text
    d["parking"] = g("parking")
    addr = N.normalize_address(g("address") or "")
    d.update({k: v for k, v in addr.items() if v})
    d["coords"] = collect_coords(snap)
