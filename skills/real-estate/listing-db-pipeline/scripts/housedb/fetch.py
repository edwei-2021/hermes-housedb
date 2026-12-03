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
    """在同一個瀏覽器 context 裡連續擷取多頁。

        with BrowserFetcher(delay=(3, 6)) as f:
            snap = f.fetch(url)                 # 物件頁
            snap = f.fetch(list_url, scrolls=4) # 列表頁：多捲幾次觸發 lazy-load

    兩次 fetch 之間會自動等待 delay 秒（隨機），控制對網站的請求頻率。
    """

    def __init__(self, delay: tuple[float, float] = (3.0, 6.0), headless: bool = True,
                 timeout_ms: int = 45_000, context_options: dict | None = None,
                 screenshot: bool = True, max_photos: int = 40):
        self.delay, self.headless, self.timeout_ms = delay, headless, timeout_ms
        self.screenshot, self.max_photos = screenshot, max_photos
        self.context_options = context_options or {}
        self._last = 0.0

    def __enter__(self):
        from playwright.sync_api import sync_playwright  # 延遲載入：離線功能不需要 Playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self.ctx = self._browser.new_context(locale="zh-TW", timezone_id="Asia/Taipei",
                                             viewport={"width": 1366, "height": 900},
                                             **self.context_options)
        return self

    def __exit__(self, *exc):
        try:
            self._browser.close()
        finally:
            self._pw.stop()

    def fetch(self, url: str, scrolls: int = 1) -> dict:
        wait = random.uniform(*self.delay) - (time.monotonic() - self._last)
        if self._last and wait > 0:
            time.sleep(wait)
        try:
            return fetch_one(self.ctx, url, self.timeout_ms, scrolls, screenshot=self.screenshot)
        finally:
            self._last = time.monotonic()

    def fetch_photos(self, snap: dict) -> list[dict]:
        """取得 snapshot 裡的照片。優先使用瀏覽器渲染頁面時已經下載的圖片（不必再發請求）；
        還沒載入的（lazy-load）才用同一個瀏覽器工作階段補抓。失敗或太小的略過。"""
        out = []
        loaded = snap.get("_images") or {}
        for url in (snap.get("images") or [])[: self.max_photos * 2]:
            if len(out) >= self.max_photos:
                break
            if url in loaded:
                data, mime = loaded[url]
                if mime.startswith("image/") and MIN_PHOTO_BYTES <= len(data) <= MAX_PHOTO_BYTES:
                    out.append({"url": url, "data": data, "mime": mime})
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


def fetch_many(urls: list[str], delay: tuple[float, float] = (3.0, 6.0), headless: bool = True,
               timeout_ms: int = 45_000, screenshot: bool = True, photos: bool = True
               ) -> tuple[list[tuple[dict, list[dict]]], list[dict]]:
    """回傳 ([(snapshot, 照片清單)], 失敗清單)。單一網址失敗不會中斷整批。"""
    results, failed = [], []
    with BrowserFetcher(delay, headless, timeout_ms, screenshot=screenshot) as f:
        for url in urls:
            try:
                snap = f.fetch(url)
                results.append((snap, f.fetch_photos(snap) if photos else []))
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
                if len(images) < 120 and resp.ok:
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
