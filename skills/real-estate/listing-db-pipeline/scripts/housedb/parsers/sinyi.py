"""信義房屋（www.sinyi.com.tw/buy/house/<id>、/rent/house/<id>）。

特性：欄位較完整，有主建物／陽台／地坪拆分、樓層、屋齡；
降價時會顯示「前價」，存進 extra.previous_price 作為價格歷史。
"""
from __future__ import annotations

import re

from .. import normalize as N
from .base import empty_listing, field, fill_common, register

LABELS = {
    "price": ["總價", "售價"],
    "unit_price": ["單價"],
    "rent": ["租金", "月租金"],
    "deposit": ["押金"],
    "building_ping": ["建坪"],
    "main_ping": ["主建物"],
    "balcony_ping": ["陽台"],
    "public_ping": ["公設", "共有部分"],
    "public_ratio": ["公設比"],
    "land_ping": ["地坪"],
    "layout": ["格局"],
    "floor": ["樓層"],
    "age": ["屋齡"],
    "building_type": ["型態"],
    "usage": ["用途"],
    "parking": ["車位"],
    "address": ["地址"],
}


# 物件編號至少含一個數字，避免把 /buy/house/list 之類的頁面當成物件
DETAIL_RE = r"https://www\.sinyi\.com\.tw/(?:buy|rent)/house/(?=[A-Za-z]*\d)[A-Za-z0-9]+$"


@register("sinyi", lambda u: "sinyi.com.tw" in u, LABELS, DETAIL_RE)
def parse(snap: dict) -> dict:
    url = snap["url"]
    text = N.clean(snap.get("text", ""))
    meta = snap.get("meta", {})
    d = empty_listing()
    d["source"], d["url"] = "sinyi", url
    m = re.search(r"/(?:buy|rent)/house/([A-Za-z0-9]+)", url)
    d["source_id"] = m.group(1) if m else url
    d["listing_type"] = "rent" if "/rent/" in url else "sale"
    d["title"] = meta.get("og:title") or snap.get("title")
    fill_common(d, text, LABELS, snap)
    d["agency"] = "信義房屋"

    prev = re.search(r"前價\s*([\d,\.]+\s*萬)", text)
    if prev:
        d["extra"]["previous_price"] = N.to_yuan(prev.group(1))
    # 降價 UI 沒寫「總價」時：從「建坪單價…」列之後的價區讀現價（舊價＋降幅%＋現價）
    if d["price"] is None:
        hu = re.search(r"建坪單價(.{0,150})", text, re.S)
        if hu:
            w = hu.group(1)
            mu = re.search(r"([\d,]+(?:\.\d+)?)\s*萬/坪", w)
            if mu:
                if d.get("unit_price") is None:
                    d["unit_price"] = N.to_yuan(mu.group(1) + "萬")
                m2 = re.search(r"([\d,]+(?:\.\d+)?)萬\s*[\d.]+\%\s*([\d,]+(?:\.\d+)?)萬", w)
                if m2:
                    d["price"] = N.to_yuan(m2.group(2) + "萬")
                    d["extra"].setdefault("previous_price", N.to_yuan(m2.group(1) + "萬"))
                else:
                    m1 = re.search(r"萬/坪\s*([\d,]+(?:\.\d+)?)萬", w)
                    if m1:
                        d["price"] = N.to_yuan(m1.group(1) + "萬")
            else:
                # 單價「詳洽經紀人員」：現價直列在標籤後、區塊以「一鍵清空」收尾
                w2 = re.split(r"一鍵清空|AI 講房", w)[0]
                m0 = re.search(r"([\d,]+(?:\.\d+)?)萬", w2)
                if m0:
                    d["price"] = N.to_yuan(m0.group(1) + "萬")
    for key, labels in {"store": ["所屬門市"], "orientation": ["建物朝向"],
                        "structure": ["建物結構"], "units_per_floor": ["該層戶數"],
                        "management_fee": ["管理費"]}.items():
        v = field(text, labels)
        if v:
            d["extra"][key] = v
    tags = field(text, ["特色"])
    if tags:
        d["extra"]["tags"] = re.split(r"[、,，\s]+", tags)
    return d
