"""平台 parser 註冊表。

本目錄下除了 base.py 以外的每個模組都會被自動載入；
模組用 @register(...) 把自己加進 SITES。
"""
from __future__ import annotations

import importlib
import pkgutil
from urllib.parse import urldefrag, urlsplit, urlunsplit

from .base import KEY_FIELDS, LISTING_FIELDS, SITES, Site, field_with_label  # noqa: F401

for _m in pkgutil.iter_modules(__path__):
    if _m.name != "base" and not _m.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_m.name}")


def site_for(url: str) -> Site:
    for s in SITES:
        if s.match(url):
            return s
    raise ValueError(f"沒有對應的 parser：{url}（已註冊：{[s.name for s in SITES]}）")


def parse(snap: dict) -> dict:
    return site_for(snap["url"]).parse(snap)


def canonical_detail_url(url: str) -> str | None:
    """若網址是任一平台的物件頁，回傳去掉查詢參數與錨點的標準網址；否則回傳 None。"""
    url = urldefrag(url.strip())[0]
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    base = urlunsplit((parts.scheme or "https", parts.netloc.lower(), path, "", ""))
    for s in SITES:
        if s.detail_re is not None and s.match(base):
            m = s.detail_re.match(base)
            if m:
                return m.group(0)
    return None


def extract_detail_links(urls) -> list[str]:
    """從一批連結中挑出物件頁，標準化並去除重複（保持原順序）。"""
    seen, out = set(), []
    for u in urls:
        c = canonical_detail_url(u or "")
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out
