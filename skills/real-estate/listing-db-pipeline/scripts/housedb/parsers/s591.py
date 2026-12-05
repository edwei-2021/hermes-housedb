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
    if len(d["coords"]) > 1:
        d["extra"]["coord_ambiguous"] = True
    return d
