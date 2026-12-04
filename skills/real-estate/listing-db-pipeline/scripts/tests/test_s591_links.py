"""591 列表頁新格式與土地頁連結的辨識與解析（離線）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb.parsers import canonical_detail_url, parse  # noqa: E402


def test_canonical_old_sale_format():
    u = "https://sale.591.com.tw/home/house/detail/2/21275300.html?itm_source=sale"
    assert canonical_detail_url(u) == "https://sale.591.com.tw/home/house/detail/2/21275300.html"


def test_canonical_new_sale_format():
    u = "https://sale.591.com.tw/detail/build/65-20993725?ref=a"
    assert canonical_detail_url(u) == "https://sale.591.com.tw/detail/build/65-20993725"


def test_canonical_land_format():
    u = "https://land.591.com.tw/sale/21308258"
    assert canonical_detail_url(u) == "https://land.591.com.tw/sale/21308258"


def test_canonical_rejects_list_pages():
    assert canonical_detail_url("https://sale.591.com.tw/?shType=list&regionid=1&section=3") is None
    assert canonical_detail_url("https://land.591.com.tw/list?region=1&kind=11&type=2&page=1") is None


def test_land_page_parse():
    snap = {
        "url": "https://land.591.com.tw/sale/21308258",
        "title": "台北市中山區建地出售-某某地產",
        "text": "總價 3,000 萬\n土地坪數 45 坪\n使用分區 住宅區\n型態 建地\n地址 台北市中山區中山北路二段100巷5號",
        "meta": {},
        "links": [],
        "xhr": [],
    }
    d = parse(snap)
    assert d["source_id"] == "21308258"
    assert d["kind"] == "土地"
    assert d["listing_type"] == "sale"
    assert d["price"] == 30000000
    assert d["district"] == "中山區"


def test_new_format_source_id():
    snap = {
        "url": "https://sale.591.com.tw/detail/build/65-20993725",
        "title": "中山區 3房 華廈",
        "text": "總價 2,500 萬\n建坪 32 坪（權狀坪數）\n地址 台北市中山區南京東路二段100號",
        "meta": {},
        "links": [],
        "xhr": [],
    }
    d = parse(snap)
    assert d["source_id"] == "20993725"
    assert d["price"] == 25000000
