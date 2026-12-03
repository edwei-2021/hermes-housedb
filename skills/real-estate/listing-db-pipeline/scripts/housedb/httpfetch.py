"""HTTP 輕通道：不開瀏覽器，用 stdlib 抓「伺服器端已渲染好」的頁面。

快照和 fetch.py 的格式相容（parser 不用改）：
  url / final_url / status / fetched_at / title / text / meta / links / images / html，
  xhr 一律為空清單，沒有 _screenshot 與 _images（那两个只有渲染層有）。

需要渲染的頁面（文字太少、或留著 ${...} 模板、要求開 JavaScript）交给
needs_render() 判定，BrowserFetcher(backend="auto") 會自動升級到 Playwright。
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

from .robots import DEFAULT_UA

MIN_TEXT_CHARS = 400          # 文字少於這個數 → 多半是前端渲染的殼
MAX_HTML_BYTES = 3_000_000    # 單頁上限，避免異常頁面吃爆記憶體

# JS 殼的明顯訊號：模板字串沒渲染、明確要求開 JavaScript
_SHELL_RES = (
    re.compile(r"\$\{\s*\w"),
    re.compile(r"(?:請)?(?:先)?啟用 JavaScript", re.I),
    re.compile(r"(?:enable|turn on).*?javascript", re.I),
    re.compile(r"(?:需要|請開啟).*?JavaScript", re.I),
)


class _HtmlParser(HTMLParser):
    """一次掃描取出 title、meta、連結、圖片與可見文字（去掉 script/style）。"""

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self.meta: dict[str, str] = {}
        self.links: list[str] = []
        self.images: list[str] = []
        self._chunks: list[str] = []
        self._skip = 0                  # 在 script/style/noscript 裡面
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
            return
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = a.get("property") or a.get("name")
            content = a.get("content")
            if key and content:
                self.meta[key] = content
        elif tag == "a" and a.get("href"):
            self.links.append(urljoin(self.base_url, a["href"]))
        elif tag == "img":
            src = a.get("src") or a.get("data-src") or a.get("data-original") or ""
            if src and not src.startswith("data:") and not re.search(r"\.svg(\?|$)", src, re.I):
                self.images.append(urljoin(self.base_url, src))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title and not self.title:
            self.title = data.strip()
        if not self._skip and data.strip():
            self._chunks.append(data.strip())

    @property
    def text(self) -> str:
        return "\n".join(self._chunks)


def fetch_http(url: str, timeout: float = 20, ua: str = DEFAULT_UA) -> dict:
    """用 urllib 抓一個頁面，回傳與 fetch.py 相容的 snapshot（xhr 恆為空清單）。"""
    req = urllib.request.Request(url, headers={"User-Agent": ua,
                                               "Accept-Language": "zh-TW,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_HTML_BYTES + 1)[:MAX_HTML_BYTES]
        charset = resp.headers.get_content_charset() or "utf-8"
        html = raw.decode(charset, "replace")
        status, final_url = resp.status, resp.geturl()
    p = _HtmlParser(final_url)
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass                       # 壞 HTML：能取多少算多少
    return {"url": url, "final_url": final_url, "status": status,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "title": p.title, "text": p.text, "meta": p.meta,
            "iframes": [], "links": p.links, "images": p.images,
            "xhr": [], "html": html}


def needs_render(snap: dict) -> bool:
    """這個快照是不是「殼」：文字太少，或留著未渲染的模板／要求開 JS 的訊號。"""
    text = (snap.get("text") or "").strip()
    if len(text) < MIN_TEXT_CHARS:
        return True
    html = snap.get("html") or ""
    return any(rx.search(text) or rx.search(html[:200_000]) for rx in _SHELL_RES)
