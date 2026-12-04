"""門牌定位（geo_door）的測試：全部用合成的 door.db，離線。

涵蓋：英文／中文欄位名的候選對應、投影座標 (>100000) 標記 needs_projection
但不轉換、唯讀（檔案內容與修改時間都不變）、檔案不存在回空清單、
環境變數 HOUSEDB_DOOR_DB 優先於預設路徑。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import geo_door  # noqa: E402


def make_db(path: Path, table: str, cols: tuple, rows: list[tuple]) -> Path:
    c = sqlite3.connect(path)
    c.execute(f'CREATE TABLE "{table}" ({", ".join(cols)})')
    c.executemany(f'INSERT INTO "{table}" VALUES ({",".join("?" * len(cols))})', rows)
    c.commit()
    c.close()
    return path


@pytest.fixture
def en_db(tmp_path):
    """一般資料庫：英文欄位，WGS84 經緯度 + 一筆 TWD97（TM2）投影值。"""
    return make_db(tmp_path / "doors_en.db", "doors",
                   ("address TEXT", "lat REAL", "lng REAL"),
                   [("台北市中山區中山北路一段100號", 25.0701, 121.5227),
                    ("台北市中山區中山北路二段200號", 25.0580, 121.5208),
                    ("台北市大安區投影里300號", 301234.5, 2780123.4)])


@pytest.fixture
def zh_db(tmp_path):
    """中文欄位名（全地址／緯度／經度）。"""
    return make_db(tmp_path / "doors_zh.db", "門牌",
                   ("全地址 TEXT", "緯度 REAL", "經度 REAL"),
                   [("新北市板橋區文化大道一段1號", 25.0130, 121.4670)])


def test_english_columns(en_db):
    hits = geo_door.find_doors("中山北路", db_path=str(en_db))
    assert len(hits) == 2                      # 投影那筆地址不符關鍵字
    assert hits[0]["address"] == "台北市中山區中山北路一段100號"
    assert hits[0]["lat"] == pytest.approx(25.0701) and hits[0]["lng"] == pytest.approx(121.5227)
    assert "needs_projection" not in hits[0]


def test_projected_coords_flagged_not_converted(en_db):
    hits = geo_door.find_doors("大安區", db_path=str(en_db))
    assert len(hits) == 1
    h = hits[0]
    assert h["needs_projection"] is True
    assert h["lat"] == 301234.5 and h["lng"] == 2780123.4   # 原值原封不動，模組不轉換


def test_chinese_columns(zh_db):
    hits = geo_door.find_doors("文化大道", db_path=str(zh_db))
    assert len(hits) == 1 and hits[0]["lat"] == pytest.approx(25.0130)
    assert "needs_projection" not in hits[0]


def test_read_only_does_not_touch_file(en_db):
    before = en_db.read_bytes()
    geo_door.find_doors("中山", db_path=str(en_db))
    assert en_db.read_bytes() == before        # immutable=1 唯讀開啟，內容不動
    with pytest.raises(sqlite3.OperationalError):
        w = sqlite3.connect(f"file:{en_db}?mode=ro&immutable=1", uri=True)
        w.execute("DROP TABLE doors")          # 證明這個開啟方式寫不進去


def test_missing_file_returns_empty(tmp_path):
    assert geo_door.find_doors("任何地址", db_path=str(tmp_path / "nope.db")) == []


def test_env_var_and_default_path(en_db, tmp_path, monkeypatch):
    monkeypatch.setenv("HOUSEDB_DOOR_DB", str(en_db))
    assert len(geo_door.find_doors("中山北路")) == 2          # 環境變數路徑生效
    monkeypatch.setattr(geo_door, "DEFAULT_PATH", str(tmp_path / "不存在.db"))
    monkeypatch.delenv("HOUSEDB_DOOR_DB")
    assert geo_door.door_db_path() is None                     # 預設檔不存在 → None
    assert geo_door.find_doors("中山北路") == []               # 不是報错，是空清單


def test_unusable_table_returns_empty(tmp_path):
    p = make_db(tmp_path / "odd.db", "other", ("name TEXT", "note TEXT"), [("x", "y")])
    assert geo_door.find_doors("x", db_path=str(p)) == []      # 沒有座標欄位 → 空
