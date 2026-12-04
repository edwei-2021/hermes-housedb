"""用 Playwright 開真的瀏覽器擷取頁面，產生 snapshot。

snapshot 格式（parser 的輸入）：
{
  "url": 要求的網址, "final_url": 轉址後的網址, "status": HTTP 狀態碼,
  "fetched_at": ISO 時間, "title": ...,
  "text": document.body.innerText,
  "meta": {name 或 property: content},
  "iframes": [iframe src], "links": [a href],
  "xhr": [{"url": ..., "status": ..., "body": JSON}],   # 頁面載入時的 JSON API 回應
  "images": [照片網址，依頁面順序],
  "html": 渲染後的 HTML,
  "_screenshot": 全頁截圖 JPEG（bytes；存檔時分離，不放進 JSON）,
  "_images": {網址: (bytes, mime)}  渲染時瀏覽器已下載的圖片（存檔時分離）
}

照片另外用 fetch_photos(snap) 下載，回傳 [{url, data, mime}]。

591 的物件資料靠前端 JS 載入，所以要等頁面跑完再取 innerText，
同時把 XHR 的 JSON 回應存下來，之後可以改寫 parser 直接吃 API 資料。
"""
from __future__ import annotations

import json
import random
import time
from datetime import datetime, timezone

from .robots import RobotsBlockedError, RobotsGate  # 擷取前的閘道（預設開啟）

EXTRACT_JS = r"""
() => ({
  title: document.title,
  text: document.body ? document.body.innerText : "",
  meta: Object.fromEntries([...document.querySelectorAll('meta')]
          .map(m => [m.getAttribute('property') || m.getAttribute('name'), m.getAttribute('content')])
          .filter(([k, v]) => k && v)),
  iframes: [...document.querySelectorAll('iframe')].map(f => f.src || f.dataset.src || '').filter(Boolean),
  links: [...document.querySelectorAll('a[href]')].map(a => a.href),
  images: (() => {
    const out = [];
    const og = document.querySelector('meta[property="og:image"]');
    if (og && og.content) out.push(og.content);
    for (const img of document.querySelectorAll('img')) {
      const src = img.currentSrc || img.src || img.dataset.src || img.dataset.original || img.dataset.lazy || '';
      if (!src || src.startsWith('data:') || /\.svg(\?|$)/i.test(src)) continue;
      // 已載入的圖要夠大；還沒載入（lazy）的先收，下載後再依大小過濾
      if (img.naturalWidth && (img.naturalWidth < 300 || img.naturalHeight < 200)) continue;
      out.push(new URL(src, location.href).href);
    }
    return [...new Set(out)];
  })(),
  html: document.documentElement.outerHTML
})
"""

MIN_PHOTO_BYTES = 15_000      # 小於這個大小的多半是圖示或 logo
MAX_PHOTO_BYTES = 8_000_000

MAX_XHR_BYTES = 2_000_000


class BrowserFetcher:
    """在同一個瀏覽器工作階段裡連續擷取多頁。

        with BrowserFetcher(delay=(3, 6)) as f:
            snap = f.fetch(url)                 # 物件頁
            snap = f.fetch(list_url, scrolls=4) # 列表頁：多捲幾次觸發 lazy-load

    兩次 fetch 之間會自動等待 delay 秒（隨機），控制對網站的請求頻率。

    backend="render"（預設）：一律用 Playwright 渲染。
    backend="auto"：先用 HTTP 輕通道（httpfetch）抓，頁面需要渲染（needs_render）
    才升級到 Playwright；瀏覽器因此延遲到真的需要時才啟動。

    robots：RobotsGate 閘道，預設開啟。每個網址擷取前先查 robots.txt，
    不允許就丟 RobotsBlockedError，交由上層記錄並暫停這個來源。
    """

    def __init__(self, delay: tuple[float, float] = (3.0, 6.0), headless: bool = True,
                 timeout_ms: int = 45_000, context_options: dict | None = None,
                 screenshot: bool = True, max_photos: int = 1, keep_photos: int = 1,
                 backend: str = "render", robots: RobotsGate | None = None):
        if backend not in ("auto", "render"):
            raise ValueError(f"backend 必須是 'auto' 或 'render'：{backend}")
        self.delay, self.headless, self.timeout_ms = delay, headless, timeout_ms
        self.screenshot, self.max_photos = screenshot, max_photos
        self.keep_photos = keep_photos   # 落地張數（1=只存封面照；其餘僅算雜湊）
        self.context_options = context_options or {}
        self.backend = backend
        self.robots = robots if robots is not None else RobotsGate()
        self._last = 0.0
        self._pw = self._browser = self.ctx = None

    def __enter__(self):
        # auto 模式延遲啟動瀏覽器：輕通道就夠用的批次完全不开 Chromium
        if self.backend == "render":
            self._start_browser()
        return self

    def _start_browser(self):
        if self.ctx is not None:
            return
        from playwright.sync_api import sync_playwright  # 延遲載入：離線功能不需要 Playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self.ctx = self._browser.new_context(locale="zh-TW", timezone_id="Asia/Taipei",
                                             viewport={"width": 1366, "height": 900},
                                             **self.context_options)

    def __exit__(self, *exc):
        if self.ctx is not None:
            try:
                if self._browser is not None:
                    self._browser.close()
            finally:
                self._pw.stop()
            self.ctx = None

    def _fetch_render(self, url: str, scrolls: int) -> dict:
        self._start_browser()
        return fetch_one(self.ctx, url, self.timeout_ms, scrolls, screenshot=self.screenshot)

    def fetch(self, url: str, scrolls: int = 1) -> dict:
        self.robots.check(url)          # 擷取前的閘道：不允許 → RobotsBlockedError
        wait = random.uniform(*self.delay) - (time.monotonic() - self._last)
        if self._last and wait > 0:
            time.sleep(wait)
        try:
            if self.backend == "auto":
                from . import httpfetch
                try:
                    snap = httpfetch.fetch_http(url)
                except Exception:
                    snap = None         # 輕通道失敗（連線、編碼…）→ 交給渲染層重試
                if snap is not None and not httpfetch.needs_render(snap):
                    return snap
            return self._fetch_render(url, scrolls)
        finally:
            self._last = time.monotonic()

    def fetch_photos(self, snap: dict) -> list[dict]:
        """取得 snapshot 裡的照片。優先使用瀏覽器渲染頁面時已經下載的圖片（不必再發請求）；
        還沒載入的（lazy-load）才用同一個瀏覽器工作階段補抓。失敗或太小的略過。
        auto 模式下若還沒啟動瀏覽器（HTTP 輕通道就夠了），改用 urllib 下載。"""
        out = []
        loaded = snap.get("_images") or {}
        # 候選窗口比 max_photos 寬：封面 URL 可能間歇 404／是 site chrome，多試幾個才不會整頁掛零
        for url in (snap.get("images") or [])[: max(self.max_photos * 2, 12)]:
            if len(out) >= self.max_photos:
                break
            if url in loaded:
                data, mime = loaded[url]
                if mime.startswith("image/") and MIN_PHOTO_BYTES <= len(data) <= MAX_PHOTO_BYTES:
                    out.append({"url": url, "data": data, "mime": mime})
                continue
            if self.ctx is None:
                photo = self._fetch_photo_http(url, snap)
                if photo:
                    out.append(photo)
                continue
            try:
                resp = self.ctx.request.get(url, headers={"Referer": snap.get("final_url") or snap["url"]},
                                            timeout=20_000)
                if not resp.ok:
                    continue
                data = resp.body()
                mime = (resp.headers.get("content-type") or "").split(";")[0]
                if not mime.startswith("image/") or not (MIN_PHOTO_BYTES <= len(data) <= MAX_PHOTO_BYTES):
                    continue
                out.append({"url": url, "data": data, "mime": mime})
                time.sleep(random.uniform(0.2, 0.6))     # 照片也不要連續猛抓
            except Exception:
                continue
        return out

    def _fetch_photo_http(self, url: str, snap: dict) -> dict | None:
        """輕通道的照片下載（urllib）。失敗、不是圖片或太小／太大時回傳 None。"""
        import urllib.request
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": self.robots.ua,
                              "Referer": snap.get("final_url") or snap["url"]})
            with urllib.request.urlopen(req, timeout=20) as resp:
                mime = (resp.headers.get("content-type") or "").split(";")[0]
                data = resp.read(MAX_PHOTO_BYTES + 1)
            if not mime.startswith("image/") or not (MIN_PHOTO_BYTES <= len(data) <= MAX_PHOTO_BYTES):
                return None
            time.sleep(random.uniform(0.2, 0.6))
            return {"url": url, "data": data, "mime": mime}
        except Exception:
            return None


def fetch_many(urls: list[str], delay: tuple[float, float] = (3.0, 6.0), headless: bool = True,
               timeout_ms: int = 45_000, screenshot: bool = True, photos: bool = True,
               backend: str = "render", robots: RobotsGate | None = None
               ) -> tuple[list[tuple[dict, list[dict]]], list[dict]]:
    """回傳 ([(snapshot, 照片清單)], 失敗清單)。單一網址失敗不會中斷整批。

    robots.txt 不允許的網址記為 error='robots_disallowed'（不重試、不硬抓）。"""
    results, failed = [], []
    with BrowserFetcher(delay, headless, timeout_ms, screenshot=screenshot,
                        backend=backend, robots=robots) as f:
        for url in urls:
            try:
                snap = f.fetch(url, scrolls=2)   # 2 捲：591 相簿 lazy-load 需要捲動才會進 _images
                results.append((snap, f.fetch_photos(snap) if photos else []))
            except RobotsBlockedError as e:
                failed.append({"url": url, "error": "robots_disallowed", "rule": e.rule})
            except Exception as e:
                failed.append({"url": url, "error": f"fetch {type(e).__name__}: {e}"})
    return results, failed


def fetch_one(ctx, url: str, timeout_ms: int, scrolls: int = 1, screenshot: bool = False) -> dict:
    page = ctx.new_page()
    xhr: list[dict] = []
    images: dict[str, tuple[bytes, str]] = {}

    def on_response(resp):
        try:
            if resp.request.resource_type == "image":
                if len(images) < 24 and resp.ok:
                    body = resp.body()
                    if MIN_PHOTO_BYTES <= len(body) <= MAX_PHOTO_BYTES:
                        images[resp.url] = (body, (resp.headers.get("content-type") or "").split(";")[0])
                return
            if resp.request.resource_type not in ("xhr", "fetch"):
                return
            if "json" not in (resp.headers.get("content-type") or ""):
                return
            body = resp.body()
            if len(body) <= MAX_XHR_BYTES:
                xhr.append({"url": resp.url, "status": resp.status, "body": json.loads(body)})
        except Exception:  # 回應被中斷或不是合法 JSON，略過
            pass

    page.on("response", on_response)
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass
        for _ in range(max(1, scrolls)):
            # 捲動觸發 lazy-load 的地圖 iframe 與列表項目
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(1500)
        data = page.evaluate(EXTRACT_JS)
        snap = {"url": url, "final_url": page.url, "status": resp.status if resp else None,
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                **data, "xhr": xhr}
        if screenshot:
            try:
                snap["_screenshot"] = page.screenshot(full_page=True, type="jpeg", quality=55)
            except Exception:
                pass
        snap["_images"] = images       # 二進位內容，不放進快照 JSON
        return snap
    finally:
        page.close()
