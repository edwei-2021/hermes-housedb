"""公設比：頁面直接值解析＋缺值推定（Ed 12-05：推定須標註）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import normalize as N  # noqa: E402
from housedb.parsers import parse  # noqa: E402

URL = "https://sale.591.com.tw/home/house/detail/2/12345.html"


def _snap(text):
    return {"url": URL, "html": "", "text": text, "status": 200, "meta": {},
            "fetched_at": "2026-12-05T10:00:00+08:00"}


def test_to_percent():
    assert N.to_percent("43%") == 0.43
    assert N.to_percent("約 20％") == 0.20
    assert N.to_percent("15.67坪") is None   # 無 % 不認
    assert N.to_percent(None) is None


def test_direct_public_ratio_from_page():
    d = parse(_snap("總價：3,500萬\n權狀坪數：36.85坪\n主建物：18.27坪\n"
                    "共用部分：15.67坪\n公設比：43%\n樓層：7F/10F\n"))
    assert d["public_ratio"] == 0.43
    assert d["public_ratio_est"] is None          # 有直接值就不推定
    assert d["raw_attrs"]["公設比"] == "43%"


def test_est_from_public_ping():
    d = parse(_snap("總價：2,000萬\n建坪：30坪\n共用部分：8坪\n樓層：3F/5F\n"))
    assert d["public_ratio"] is None
    assert abs(d["public_ratio_est"] - 0.267) < 0.001
    assert "推定" in d["raw_attrs"]["公設比"]      # 標註


def test_est_upper_bound_from_main_ping():
    d = parse(_snap("總價：2,000萬\n權狀坪數：40坪\n主建物：30坪\n樓層：2F/4F\n"))
    assert d["public_ratio"] is None
    assert abs(d["public_ratio_est"] - 0.25) < 0.001


def test_no_ratio_no_crash():
    d = parse(_snap("總價：1,000萬\n樓層：2F\n"))
    assert d["public_ratio"] is None and d["public_ratio_est"] is None
