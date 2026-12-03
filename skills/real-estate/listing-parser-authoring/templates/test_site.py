"""<平台> parser 測試範本。

複製到 listing-db-pipeline/scripts/tests/test_<平台>.py，
fixture 放在 listing-db-pipeline/examples/fixtures/<平台>_<編號>.json。
斷言要寫「從頁面上肉眼可以確認的值」，不要只是把目前的輸出抄進來。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import parsers  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_example_sale():
    d = parsers.parse(load("example_ABC123.json"))     # TODO：fixture 檔名
    assert d["source"] == "example" and d["source_id"] == "ABC123"
    assert d["listing_type"] == "sale"
    assert d["price"] == 15_800_000                       # 1,580 萬
    assert d["building_ping"] == 32.5
    assert (d["floor"], d["total_floors"]) == (8, 15)
    assert d["road"] == "民生東路五段"
    assert d["coords"], "至少要有一組座標，否則去重只能靠路段"


def test_example_missing_fields_are_expected():
    """記錄這個平台本來就不提供的欄位，避免之後誤以為是 parser 壞掉。"""
    d = parsers.parse(load("example_ABC123.json"))
    assert d["built_year"] is None    # TODO：例如此平台不標屋齡
