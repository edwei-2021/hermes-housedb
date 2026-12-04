"""檔案儲存：頁面快照、截圖、照片。

資料目錄（預設為資料庫所在目錄）：

    <data_dir>/
      snapshots/2026/12/<raw_page_id>_<sha8>.json.gz   頁面快照：HTML、文字、meta、連結、XHR JSON
      screenshots/2026/12/<raw_page_id>.jpg            全頁截圖（選用）
      media/ab/<sha256>.<ext>                          照片，依內容雜湊去重

資料庫只存路徑與雜湊；檔案永不覆寫，所以解析規則修正後可以隨時重新解析。
"""
from __future__ import annotations

import gzip
import hashlib
import os
import io
import json
from datetime import datetime, timezone
from pathlib import Path

from . import slim

try:  # Pillow 是選用的：有的話記錄照片尺寸與感知雜湊（dHash），用來比對不同平台的同一張照片
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

MIME_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
            "image/avif": "avif"}


def _month_dir(base: Path, sub: str, when: str | None) -> Path:
    try:
        dt = datetime.fromisoformat(when) if when else datetime.now(timezone.utc)
    except ValueError:
        dt = datetime.now(timezone.utc)
    d = base / sub / f"{dt:%Y}" / f"{dt:%m}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def split_binary(snap: dict) -> tuple[dict, bytes | None]:
    """把 snapshot 裡的二進位內容（截圖）分離出來，剩下的可以存成 JSON。"""
    snap = dict(snap)
    shot = snap.pop("_screenshot", None)
    snap.pop("_images", None)          # 照片另外存（db.add_photos），不放進快照 JSON
    return snap, shot


def save_snapshot(data_dir: Path, raw_id: int, snap: dict, keep_html: bool | None = None) -> tuple[str, str, int]:
    """寫入壓縮的快照檔，回傳 (相對路徑, sha256, 位元組數)。

    HTML 預設不保留（Ed 12-04 決定，由 Ed 開關）：keep_html=True 或環境變數
    HOUSEDB_KEEP_HTML=1 才存瘦身版 HTML；不存時快照留文字＋meta＋原始 HTML sha256 溯源。
    """
    if keep_html is None:
        keep_html = os.environ.get("HOUSEDB_KEEP_HTML", "") == "1"
    snap = slim.slim_snapshot(snap)
    if not keep_html:
        snap.pop("html", None)
    body = json.dumps(snap, ensure_ascii=False, sort_keys=True).encode("utf-8")
    sha = hashlib.sha256(body).hexdigest()
    d = _month_dir(data_dir, "snapshots", snap.get("fetched_at"))
    path = d / f"{raw_id}_{sha[:8]}.json.gz"
    with gzip.open(path, "wb", compresslevel=6) as f:
        f.write(body)
    return str(path.relative_to(data_dir)), sha, path.stat().st_size


def load_snapshot(data_dir: Path, rel_path: str) -> dict:
    with gzip.open(Path(data_dir) / rel_path, "rb") as f:
        return json.loads(f.read().decode("utf-8"))


SHOT_WEBP_QUALITY = 50          # 截圖轉 WebP 的品質（實測 752KB JPEG → 449KB，省 40%，全頁證據可讀）


def _to_webp(data: bytes) -> tuple[bytes, str] | None:
    """把截圖（JPEG/PNG bytes）轉 WebP；失敗或缺 Pillow 回 None。"""
    if Image is None:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        if img.format == "WEBP":
            return None
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "WEBP", quality=SHOT_WEBP_QUALITY, method=4)
        out = buf.getvalue()
        return (out, "webp") if len(out) < len(data) else None
    except Exception:
        return None


def save_screenshot(data_dir: Path, raw_id: int, fetched_at: str | None, data: bytes) -> str:
    conv = _to_webp(data)
    ext = conv[1] if conv else "jpg"
    d = _month_dir(data_dir, "screenshots", fetched_at)
    path = d / f"{raw_id}.{ext}"
    path.write_bytes(conv[0] if conv else data)
    return str(path.relative_to(data_dir))


def dhash(data: bytes, size: int = 8) -> str | None:
    """64 位元的差異雜湊（difference hash）。重新壓縮、縮放後的同一張照片，漢明距離通常在 6 以內。"""
    if Image is None:
        return None
    try:
        img = Image.open(io.BytesIO(data)).convert("L").resize((size + 1, size))
    except Exception:
        return None
    px = list(img.tobytes())          # L 模式：每個像素 1 byte
    bits = 0
    for row in range(size):
        for col in range(size):
            bits = (bits << 1) | (px[row * (size + 1) + col] > px[row * (size + 1) + col + 1])
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def image_info(data: bytes) -> tuple[int | None, int | None, str | None]:
    if Image is None:
        return None, None, None
    try:
        img = Image.open(io.BytesIO(data))
        return img.width, img.height, Image.MIME.get(img.format)
    except Exception:
        return None, None, None


def photo_info(data: bytes, mime: str | None) -> dict:
    """計算照片資訊但不寫檔（只要雜湊做比對时用，見 add_photos 的 keep 邏輯）。"""
    sha = hashlib.sha256(data).hexdigest()
    w, h, detected = image_info(data)
    mime = detected or (mime or "").split(";")[0].strip() or "application/octet-stream"
    return {"sha256": sha, "path": None, "bytes": len(data), "mime": mime,
            "width": w, "height": h, "dhash": dhash(data)}


def save_photo(data_dir: Path, data: bytes, mime: str | None) -> dict:
    """寫入照片檔（同內容只存一份），回傳照片資訊。"""
    info = photo_info(data, mime)
    ext = MIME_EXT.get(info["mime"], "bin")
    d = Path(data_dir) / "media" / info["sha256"][:2]
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{info['sha256']}.{ext}"
    if not path.exists():
        path.write_bytes(data)
    info["path"] = str(path.relative_to(data_dir))
    return info
