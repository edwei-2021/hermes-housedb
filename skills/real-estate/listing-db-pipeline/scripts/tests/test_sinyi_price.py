"""信義降價 UI（無「總價」標籤）的現價/舊價提取（離線，文本取自真實快照）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb.parsers import parse  # noqa: E402

TAIL = "\n一鍵清空\n看格局\n請注意，上方物件照片如有街景，為物件附近環境介紹，非物件本身。\n"


def _snap(url, text):
    return {"url": url, "title": "松山區套房", "text": text, "meta": {}, "links": [], "xhr": []}


def test_discount_header_gives_current_price():
    t = ("地址台北市松山區民生東路五段建坪單價99.48 萬/坪\n1,258萬\n9.54%1,138萬" + TAIL
         + "\n建坪11.44坪\n")
    d = parse(_snap("https://www.sinyi.com.tw/buy/house/9006JJ", t))
    assert d["price"] == 11380000
    assert d["extra"]["previous_price"] == 12580000
    assert d["unit_price"] == 994800


def test_discount_with_parking_note():
    t = ("建坪單價\n不含車位\n含車位\n145.06 萬/坪\n3,488萬\n8.6%3,188萬\n(含車位價)" + TAIL
         + "\n建坪27.89坪\n")
    d = parse(_snap("https://www.sinyi.com.tw/buy/house/1196FG", t))
    assert d["price"] == 31880000
    assert d["extra"]["previous_price"] == 34880000


def test_single_price_after_unit():
    t = "建坪單價145.17 萬/坪\n2,674萬" + TAIL + "\n建坪18.42坪\n"
    d = parse(_snap("https://www.sinyi.com.tw/buy/house/99693J", t))
    assert d["price"] == 26740000
    assert "previous_price" not in d["extra"]


def test_labeled_total_price_still_wins():
    t = "總價 2,500 萬\n建坪單價80 萬/坪\n1,900萬\n5%1,805萬\n建坪 31 坪"
    d = parse(_snap("https://www.sinyi.com.tw/buy/house/TEST01", t))
    assert d["price"] == 25000000


def test_negotiated_unit_price_direct_list():
    t = ("建坪單價詳洽經紀人員地坪單價詳洽經紀人員\n2,200萬\n(含車位價)\n一鍵清空\nAI 講房"
         + "\n建坪20.04坪\n")
    d = parse(_snap("https://www.sinyi.com.tw/buy/house/6458DY", t))
    assert d["price"] == 22000000
