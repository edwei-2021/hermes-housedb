"""591 房屋交易網（sale.591.com.tw / rent.591.com.tw）。

特性：物件資料由前端 JS 載入，未完成渲染時頁面會留下 ${price} 之類的模板字串，
所以價格、坪數、路段都有 meta description 的退路。頁面常有兩個地圖 iframe
（物件與門市），座標全部保留，由去重階段取共識。
"""
from __future__ import annotations

import re

from .. import normalize as N
from .base import empty_listing, field, fill_common, register

LABELS = {
    "price": ["總價", "售價"],
    "unit_price": ["單價"],
    "rent": ["租金", "月租"],
    "deposit": ["押金"],
    "building_ping": ["建坪", "權狀坪數", "坪數"],
    "main_ping": ["主建物"],
    "balcony_ping": ["陽台"],
    "public_ping": ["公設", "共用部分"],
    "public_ratio": ["公設比"],
    "land_ping": ["土地坪數", "地坪"],
    "layout": ["格局"],
    "floor": ["樓層"],
    "age": ["屋齡"],
    "building_type": ["型態"],
    "usage": ["法定用途", "用途"],
    "parking": ["車位"],
    "address": ["地址", "社區"],
}


DETAIL_RE = (r"https://(?:sale\.591\.com\.tw/(?:home/house/detail/\d+/\d+\.html|detail/\w+/\d+-\d+)"
             r"|rent\.591\.com\.tw/(?:home/)?\d+"
             r"|land\.591\.com\.tw/sale/\d+)$")


@register("591", lambda u: "591.com.tw" in u, LABELS, DETAIL_RE)
def parse(snap: dict) -> dict:
    url = snap["url"]
    text = N.clean(snap.get("text", ""))
    meta = snap.get("meta", {})
    d = empty_listing()
    d["source"], d["url"] = "591", url
    m = (re.search(r"/detail/\d+/(\d+)\.html", url)
         or re.search(r"sale\.591\.com\.tw/detail/\w+/\d+-(\d+)", url)
         or re.search(r"land\.591\.com\.tw/sale/(\d+)", url)
         or re.search(r"rent\.591\.com\.tw/(?:home/)?(\d+)", url))
    d["source_id"] = m.group(1) if m else url
    d["listing_type"] = "rent" if "rent.591" in url else "sale"
    d["title"] = meta.get("og:title") or snap.get("title")
    fill_common(d, text, LABELS, snap)
    if d["listing_type"] == "rent":
        # 12-09 修（Ed 指正 22369687 月租 888）：fill_common 的「租金」欄標籤會中招
        # 行銷文案「租金包含網路,另有額外費用888元/月」→ 誤取管理費/附加費。
        # 正典＝規格表結構（標籤「租金」獨立一行＋純數字值）；退路依序 hero 窗、og desc。
        d["price"] = _rent_price(text, meta) or d["price"]
    if "land.591" in url:
        d["kind"] = "土地"

    desc = N.clean(meta.get("description") or meta.get("og:description") or "")
    if d["price"] is None and d["listing_type"] == "sale":
        mm = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*萬", desc)
        d["price"] = N.to_yuan(mm.group(0)) if mm else None
    if d["price"] is None and d["listing_type"] == "rent":
        mm = re.search(r"(\d[\d,]*)\s*元\s*/\s*月", desc)
        d["price"] = N.to_yuan(mm.group(0)) if mm else None
    if d["building_ping"] is None:
        d["building_ping"] = N.to_ping(desc)
    if not d["road"]:
        addr = N.normalize_address(desc)
        d.update({k: v for k, v in addr.items() if v and not d.get(k)})
    if d["rooms"] is None and d["title"]:
        d.update({k: v for k, v in N.parse_layout(d["title"]).items() if v is not None})

    # 仲介公司：優先用「經紀業」標籤，其次是標題「-某某房屋某某店」的後段
    agency = field(text, ["經紀業", "仲介公司"])
    if not agency and d["title"] and "-" in d["title"]:
        agency = d["title"].rsplit("-", 1)[1].strip()
    d["agency"] = agency
    for key, labels in {"management_fee": ["管理費"], "decoration": ["裝潢程度"],
                        "with_lease": ["帶租約"], "orientation": ["朝向"]}.items():
        v = field(text, labels)
        if v:
            d["extra"][key] = v
    _enrich_union(d, snap, text)
    if len(d["coords"]) > 1:
        d["extra"]["coord_ambiguous"] = True
    return d


# ---------------------------------------------------------------- 5A∪1127A 全覆蓋補強
#
# 租屋與車位詳情頁的關鍵欄位不在「標籤：值」表格裡，而在頁首 hero 文字
# （「13.75坪 | 5F/12F | 電梯大樓 | 40,000 | 元/月」）與內嵌 JSON
# （"latitude"/"longitude"、站點座標三元組）。全部只做「缺才補」，
# 不動既有 sale 頁解析（1127A 已驗證的正則，Ed 2026-12-06）。
# 分隔符同時容忍換行與範例文字的 " | "。

_SEP = r"[\s|]*"
_RENT_KIND_RE = re.compile(r"(獨立套房|分租套房|整層住家|雅房)")
_DISTRICT_RE = re.compile(r"(?:^|\n)([\u4e00-\u9fa5]{1,3}區)(?:\n|$)")
_LEAD_ID_RE = re.compile(r"(?<![0-9A-Za-z])[RQ]\d{7,9}")
_SHAPE_RE = re.compile(r"(電梯大樓|住宅大樓|華廈|公寓|透天厝)")
_PARK_TYPE_RE = re.compile(r"(坡道機械|坡道平面|坡機械|坡平面|機械車位|機械式|平面式)")
_FLOOR_RE = re.compile(r"((?:B?\d+(?:-\d+)?F)" + _SEP + r"/" + _SEP + r"(?:共)?" +
                       _SEP + r"(?:B?\d+F|\d+F))")
_RENT_PRICE_RE = re.compile(r"([\d,]{3,8})" + _SEP + r"元\s*/\s*月")
_ADDR_RE = re.compile(r"地" + _SEP + r"址" + _SEP + r"[:：]?" + _SEP +
                      r"([\u4e00-\u9fa5][^\s|]{2,30})")
_COMMUNITY_RE = re.compile(r"所屬社區" + _SEP + r"[:：]?" + _SEP +
                           r"([^\s|:：]{2,24})")
_HERO_PING_RE = re.compile(r"([\d.]+)\s*坪")
_LATLNG_RE = re.compile(r'"latitude"\s*:\s*"?([\d.]+)"?[,}]')
_LNGLAT_RE = re.compile(r'"longitude"\s*:\s*"?([\d.]+)"?[,}]')
# 站點三元組："站名", "25.056948", "121.540387"（1127A 租屋座標來源）
_PIN_RE = re.compile(r'"([\u4e00-\u9fff][^"]{2,30})",\s*"(2[2-5]\.[0-9]{4,})",\s*"(12[0-9]\.[0-9]{4,})"')


def _unescape(html: str) -> str:
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), html or "")


_RENT_SPEC_RE = re.compile(r"租金\s*\n\s*([\d,]{3,8})\s*元\s*/\s*月")
_RENT_HERO_RE = re.compile(r"([\d,]{3,8})\s*元\s*/\s*月")
_RENT_BAD_PRE = ("管理費", "清潔費", "服務費", "費用", "附加")


def _rent_price(text: str, meta: dict) -> "int | None":
    """租賃月租正典：規格表「租金」獨立標籤行＋純數字值 > hero 窗（排除費用詞前導）> og desc。"""
    m = _RENT_SPEC_RE.search(text)
    if m:
        return N.to_yuan(m.group(1) + "元")
    hero = _hero_window(text)
    for hm in _RENT_HERO_RE.finditer(hero):
        pre = hero[max(0, hm.start() - 8):hm.start()]
        if any(w in pre for w in _RENT_BAD_PRE):
            continue
        return N.to_yuan(hm.group(1) + "元")
    desc = N.clean(meta.get("description") or meta.get("og:description") or "")
    m = _RENT_HERO_RE.search(desc)
    return N.to_yuan(m.group(1) + "元") if m else None


def _hero_window(text: str) -> str:
    """掛牌編號附近的 hero 文字（含列表→詳情都會出現的頁首區塊）。

    頁首導覽選單本身含「整層住家」「車位」等詞，直接搜前 2000 字會誤判，
    一律以掛牌編號 (R/Q+代碼) 為錨切窗。
    """
    m = _LEAD_ID_RE.search(text)
    if not m:
        return text[:2000]
    return text[max(0, m.start() - 400): m.end() + 600]


def _enrich_union(d: dict, snap: dict, text: str) -> None:
    html = snap.get("html") or ""
    u = _unescape(html)
    hero = _hero_window(text)

    if d["listing_type"] == "rent":
        # hero 徽章（頁首第一屏）是掛牌類型的權威來源；詳情表格的
        # 「租屋類型」常是經紀人誤填（1127A 口徑以徽章為準）。
        # 只搜掛牌編號「之後」的文字：編號之前的導覽選單自帶
        # 「整層住家/獨立套房/分租套房/雅房」目錄詞，會誤染。
        anchor = _LEAD_ID_RE.search(text)
        m = _RENT_KIND_RE.search(text[anchor.end(): anchor.end() + 1200]) if anchor else None
        if m:
            if d["extra"].get("rent_kind") and d["extra"]["rent_kind"] != m.group(1):
                d["extra"]["rent_kind_table"] = d["extra"]["rent_kind"]
            d["extra"]["rent_kind"] = m.group(1)
        if d["price"] is None:
            m = _RENT_PRICE_RE.search(text)
            if m:
                d["price"] = N.to_yuan(m.group(1) + "元")

    if not d["district"]:
        m = _DISTRICT_RE.search(hero)
        if m:
            d["district"] = m.group(1)
    if d["building_type"] is None:
        m = _SHAPE_RE.search(text)
        if m:
            d["building_type"] = m.group(1)
    if d["floor"] is None:
        m = _FLOOR_RE.search(text)
        if m:
            d["floor"] = re.sub(r"\s|\|", "", m.group(1))
    if d["building_ping"] is None:
        m = _HERO_PING_RE.search(text)
        if m:
            try:
                d["building_ping"] = float(m.group(1))
            except ValueError:
                pass
    if not d["road"]:
        m = _ADDR_RE.search(text)
        pin = _PIN_RE.search(u)
        if m:
            addr = N.normalize_address(m.group(1))
            d.update({k: v for k, v in addr.items() if v and not d.get(k)})
        elif pin:
            addr = N.normalize_address(pin.group(1))
            d.update({k: v for k, v in addr.items() if v and not d.get(k)})
    if not d["extra"].get("community"):
        m = _COMMUNITY_RE.search(text)
        if m and "無" != m.group(1):
            d["extra"]["community"] = m.group(1)

    # 車位判定只認結構信號（12-09 教訓：房屋賣點常寫「雙車位/三車位」、
    # hero 常含「含車位價格／坡平」，關鍵字誤染 761 筆房屋進車位池）：
    # ①出售頁規格表專用欄「車位坪數／車位種類」（房屋頁只有「車位：X坪…
    #   已含售金內」附屬描述，不會出現該欄名）；
    # ②麵包屑類型槽＝「○○區 車位 (掛牌編號|多少萬)」（房屋該槽是電梯大樓等）。
    is_park = d.get("kind") == "車位" or "車位坪數" in text or "車位種類" in text \
        or re.search(r"[\u4e00-\u9fa5]{1,4}區\s+車位\s+(?=[RQ]?\d|[\d,]+萬|\d+\s*元)", hero)
    if is_park:
        d["kind"] = "車位"
        if not d["extra"].get("park_type"):
            m = _PARK_TYPE_RE.search(text)
            if m:
                d["extra"]["park_type"] = m.group(1)

    # 座標：SSR 內嵌 JSON 優先補進 coords（車位頁都沒有地圖 iframe）
    have = {(round(c[0], 5), round(c[1], 5)) for c in d["coords"]}
    la, ln, pin = _LATLNG_RE.search(u), _LNGLAT_RE.search(u), _PIN_RE.search(u)
    if la and ln:
        pt = (float(la.group(1)), float(ln.group(1)))
        if (round(pt[0], 5), round(pt[1], 5)) not in have:
            d["coords"].insert(0, pt)
    elif pin:
        pt = (float(pin.group(2)), float(pin.group(3)))
        if (round(pt[0], 5), round(pt[1], 5)) not in have:
            d["coords"].insert(0, pt)
