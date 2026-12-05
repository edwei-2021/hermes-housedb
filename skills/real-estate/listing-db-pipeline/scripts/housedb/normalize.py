"""欄位正規化：價格、坪數、樓層、格局、地址、座標。

所有解析函式在無法判讀時回傳 None，不丟例外，讓上游 parser 可以逐欄嘗試。
"""
from __future__ import annotations

import math
import re
from urllib.parse import unquote

_FULLWIDTH = str.maketrans("０１２３４５６７８９．，／：", "0123456789.,/:")

# 台灣本島與離島的大致範圍，用來過濾不合理的座標
TW_LAT = (21.8, 26.5)
TW_LNG = (118.0, 122.2)

# 順序有意義：越精確的寫在越前面（例如「農地」要在「土地」之前）
BUILDING_TYPES = {
    "公寓": "公寓",
    "電梯大樓": "電梯大樓",
    "大樓": "電梯大樓",
    "華廈": "華廈",
    "透天厝": "透天厝",
    "透天": "透天厝",
    "別墅": "別墅",
    "套房": "套房",
    "店面": "店面",
    "店鋪": "店面",
    "辦公": "辦公",
    "廠房": "廠房",
    "廠辦": "廠房",
    "倉庫": "廠房",
    "車位": "車位",
    "建地": "建地",
    "農地": "農地",
    "工業地": "工業地",
    "林地": "林地",
    "土地": "土地",
}

# 型態 → 標的類型
KIND_OF_TYPE = {
    "公寓": "住宅", "電梯大樓": "住宅", "華廈": "住宅", "透天厝": "住宅", "別墅": "住宅", "套房": "住宅",
    "店面": "店面", "辦公": "辦公", "廠房": "廠房", "車位": "車位",
    "建地": "土地", "農地": "土地", "工業地": "土地", "林地": "土地", "土地": "土地",
}
KINDS = ["住宅", "土地", "店面", "辦公", "廠房", "車位", "其他"]


def clean(s: str | None) -> str:
    if not s:
        return ""
    return s.translate(_FULLWIDTH).replace("　", " ").strip()


def to_number(s: str | None) -> float | None:
    s = clean(s).replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def to_yuan(s: str | None) -> int | None:
    """'2,088萬' -> 20880000；'25,000元/月' -> 25000；'1.2億' -> 120000000"""
    s = clean(s).replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(億|萬)?", s)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2)
    if unit == "億":
        n *= 100_000_000
    elif unit == "萬":
        n *= 10_000
    return int(round(n))


def to_ping(s: str | None) -> float | None:
    s = clean(s)
    if not s or s in {"--", "-"}:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*坪", s.replace(",", ""))
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:m²|㎡|平方公尺)", s)
    if m:
        return round(float(m.group(1)) * 0.3025, 2)
    return None


def to_percent(s: str | None) -> float | None:
    """'43%' / '約 43％' → 0.43。沒有 % 符號的一律不認（避免拿坪數誤猜）。"""
    s = clean(s)
    m = re.search(r"(\d+(?:\.\d+)?)\s*[%％]", s)
    return round(float(m.group(1)) / 100, 4) if m else None


def area_basis_of(label: str | None) -> str | None:
    """從來源標籤判斷坪數口徑：'權狀'／'登記' → '權狀'；'使用' → '使用'；其他 → None（未知）。

    口徑決定單價能不能算：只有權狀坪數可以當單價的分母，使用坪一律不參與
    （決定紀錄 2026-12-04 C）。標籤不明確時保持 None，不猜。"""
    s = clean(label)
    if "權狀" in s or "登記" in s:
        return "權狀"
    if "使用" in s:
        return "使用"
    return None


def _floor_token(tok: str) -> int | None:
    tok = tok.upper().strip()
    if tok.startswith("B"):
        n = to_number(tok[1:])
        return -int(n) if n is not None else None
    n = to_number(tok)
    return int(n) if n is not None else None


def parse_floor(s: str | None) -> tuple[int | None, int | None]:
    """'4樓/4樓'、'4F/4F'、'4/4樓'、'B1/12' -> (floor, total_floors)。
    整棟（透天）回傳 (None, total)。"""
    s = clean(s)
    if not s:
        return None, None
    s = s.replace("樓", "").replace("F", "").replace("f", "").replace("層", "")
    if "/" in s:
        a, b = s.split("/", 1)
        if "整棟" in a or "全" in a:
            return None, _floor_token(b)
        return _floor_token(a), _floor_token(b)
    return _floor_token(s), None


def parse_layout(s: str | None) -> dict:
    s = clean(s)
    out = {"rooms": None, "halls": None, "baths": None}
    for key, ch in (("rooms", "房"), ("halls", "廳"), ("baths", "衛")):
        m = re.search(r"(\d+)\s*" + ch, s)
        if m:
            out[key] = int(m.group(1))
    return out


def built_year_from_age(age: float | None, ref_year: int) -> int | None:
    if age is None:
        return None
    return int(round(ref_year - age))


def normalize_building_type(s: str | None) -> str | None:
    s = clean(s)
    for k, v in BUILDING_TYPES.items():
        if k in s:
            return v
    return None


_ADDR_RE = re.compile(
    r"(?P<city>[^\s]{2}[市縣])?(?P<district>[^\s市縣]{1,3}?[區鄉鎮市])?"
    r"(?P<road>[^\s\d區縣，,。:：]{1,10}?(?:路|街|大道)(?:[一二三四五六七八九十]+段)?)"
)


def normalize_address(s: str | None) -> dict:
    """抽出 city / district / road。'臺'統一為'台'；門牌一律捨棄（多數平台本來就不給）。"""
    s = clean(s).replace("臺", "台").replace(" ", "")
    out = {"city": None, "district": None, "road": None}
    m = _ADDR_RE.search(s)
    if m:
        out.update({k: v for k, v in m.groupdict().items() if v})
    return out


_COORD_PATTERNS = [
    re.compile(r"[?&](?:q|query|center|ll|destination|daddr)=(-?\d{1,3}\.\d+),\s*(-?\d{1,3}\.\d+)"),
    re.compile(r"@(-?\d{1,3}\.\d+),(-?\d{1,3}\.\d+)"),
    re.compile(r"!3d(-?\d{1,3}\.\d+)!4d(-?\d{1,3}\.\d+)"),
]


def coords_from_url(url: str) -> tuple[float, float] | None:
    url = unquote(url or "")
    for pat in _COORD_PATTERNS:
        m = pat.search(url)
        if m:
            lat, lng = float(m.group(1)), float(m.group(2))
            if valid_tw_coord(lat, lng):
                return lat, lng
    return None


def valid_tw_coord(lat: float, lng: float) -> bool:
    return TW_LAT[0] <= lat <= TW_LAT[1] and TW_LNG[0] <= lng <= TW_LNG[1]


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1 = map(math.radians, a)
    lat2, lng2 = map(math.radians, b)
    d = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 2 * 6_371_000 * math.asin(math.sqrt(d))


def classify_kind(building_type: str | None, *texts: str | None) -> str | None:
    """判斷標的類型（住宅／土地／店面／辦公／廠房／車位）。先看正規化後的型態，再看標題等文字。"""
    if building_type and building_type in KIND_OF_TYPE:
        return KIND_OF_TYPE[building_type]
    joined = " ".join(t for t in texts if t)
    for kw, kind in (("建地", "土地"), ("農地", "土地"), ("工業地", "土地"), ("土地", "土地"),
                     ("店面", "店面"), ("廠房", "廠房"), ("辦公", "辦公"), ("車位", "車位")):
        if kw in joined:
            return kind
    return "住宅" if building_type else None


_DATE_RE = re.compile(r"(20\d{2}|1\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def parse_date(s: str | None) -> str | None:
    """「2026-11-30」「2026/11/30」「115年11月30日」（民國）→ ISO 日期 '2026-11-30'。"""
    m = _DATE_RE.search(clean(s))
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    if y < 1911:
        y += 1911
    try:
        from datetime import date
        return date(y, mo, d).isoformat()
    except ValueError:
        return None
