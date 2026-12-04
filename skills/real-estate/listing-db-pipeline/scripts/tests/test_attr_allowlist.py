"""parser 欄位白名單＋導覽雜訊回填清除（Ed 2026-12-04 決定）。"""
import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import cli, db  # noqa: E402
from housedb.parsers.base import extract_kv  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "a.db"))
    c.execute("INSERT INTO listing (source, source_id, listing_type, attrs) VALUES ('591','t1','sale','{}')")
    c.commit()
    return c


def test_parser_attr_allowlist(conn):
    db.set_attr(conn, 1, "公設比", "18%", source="parser")           # 白名單內
    db.set_attr(conn, 1, "客戶服務", "在線客服 電話客服", source="parser")  # 導覽雜訊
    db.set_attr(conn, 1, "北歐風", "查看案例", source="parser")
    db.set_attr(conn, 1, "土地持分", "持分100%", source="parser")
    db.set_attr(conn, 1, "任意人工欄", "值", source="manual")          # 人工不受限
    keys = {r["key"] for r in db.listing_attrs(conn, 1)}
    assert {"公設比", "土地持分", "任意人工欄"} <= keys
    assert not ({"客戶服務", "北歐風"} & keys)


def test_cleanup_attrs_backfill(conn, capsys):
    # 模擬舊資料：直接繞過 set_attr 塞垃圾進去
    conn.execute("INSERT INTO listing_attr (listing_id,key,value,source,created_at) VALUES (1,'房貸試算','0.0437','parser','2026-12-01')")
    conn.execute("INSERT INTO listing_attr (listing_id,key,value,source,created_at) VALUES (1,'總價','2498萬','parser','2026-12-01')")
    conn.commit()
    rc = cli.cmd_cleanup_attrs(conn, argparse.Namespace(dry_run=True))
    assert rc == 0
    assert conn.execute("SELECT COUNT(*) FROM listing_attr").fetchone()[0] == 2  # dry-run 不動手
    rc = cli.cmd_cleanup_attrs(conn, argparse.Namespace(dry_run=False))
    assert rc == 0
    rows = db.listing_attrs(conn, 1)
    assert [r["key"] for r in rows if r["source"] == "parser"] == ["總價"]
    # 全文索引同步重建：垃圾詞不在文件中
    doc = conn.execute("SELECT text FROM listing_doc WHERE listing_id=1").fetchone()[0]
    assert "房貸試算" not in doc and "總價" in doc


def test_extract_kv_drops_punctuation_value():
    out = extract_kv({"html": "<dl><dt>公設比</dt><dd>：</dd><dt>格局</dt><dd>3房2廳</dd></dl>", "text": ""})
    assert "公設比" not in out
    assert out.get("格局") == "3房2廳"
