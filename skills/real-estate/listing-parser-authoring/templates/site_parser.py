"""<平台名稱>（<網域>）。

複製到 housedb/parsers/<平台>.py 後修改標示 TODO 的地方。
檔名不能以底線開頭，否則 parsers/__init__.py 不會自動載入。

特性：<記錄這個平台的特殊行為，例如資料由 API 載入、坪數定義、座標來源>
"""
from __future__ import annotations

import re

from .. import normalize as N
from .base import empty_listing, field, fill_common, register

SOURCE = "example"          # TODO：平台代號，會存進 listing.source，建立後不要再改

# TODO：鍵必須是 base.LABEL_KEYS 之一；每個值是依序嘗試的標籤清單，精確的放前面
LABELS = {
    "price": ["總價", "售價"],
    "unit_price": ["單價"],
    "rent": ["租金", "月租"],
    "deposit": ["押金"],
    "building_ping": ["建坪", "權狀坪數"],
    "main_ping": ["主建物"],
    "balcony_ping": ["陽台"],
    "public_ping": ["公設"],
    "land_ping": ["地坪", "土地坪數"],
    "layout": ["格局"],
    "floor": ["樓層"],
    "age": ["屋齡"],
    "building_type": ["型態", "類型"],
    "usage": ["用途", "法定用途"],
    "parking": ["車位"],
    "address": ["地址"],
}


def _matches(url: str) -> bool:
    return "example.com.tw" in url          # TODO：網址判斷


@register(SOURCE, _matches, LABELS)
def parse(snap: dict) -> dict:
    url = snap["url"]
    text = N.clean(snap.get("text", ""))
    meta = snap.get("meta", {})

    d = empty_listing()
    d["source"], d["url"] = SOURCE, url
    m = re.search(r"/house/(\w+)", url)     # TODO：從網址取出平台物件編號
    d["source_id"] = m.group(1) if m else url
    d["listing_type"] = "rent" if "/rent/" in url else "sale"   # TODO：出售／出租判斷
    d["title"] = meta.get("og:title") or snap.get("title")

    fill_common(d, text, LABELS, snap)      # 依 LABELS 填入共通欄位、收集座標

    # TODO：平台特有的處理，例如：
    # - 從 XHR JSON 讀資料（比文字穩定）：for x in snap.get("xhr", []): ...
    # - meta description 備援
    # - 仲介公司名稱（不要存經紀人個人姓名、電話）
    d["agency"] = field(text, ["仲介公司", "經紀業"])

    # 平台特有、去重用不到的欄位放 extra
    for key, labels in {"management_fee": ["管理費"], "orientation": ["朝向"]}.items():
        v = field(text, labels)
        if v:
            d["extra"][key] = v
    return d
