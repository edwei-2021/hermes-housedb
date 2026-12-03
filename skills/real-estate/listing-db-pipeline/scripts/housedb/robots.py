"""robots.txt 閘道（決定紀錄 2026-12-04 第 4 條：預設開啟）。

規則：
  - 擷取任何網址前先問這裡的 allow(url)。
  - 每個站點（scheme+host+port）的 /robots.txt 快取 24 小時，
    目錄可用環境變數 HOUSEDB_ROBOTS_CACHE 指定（預設 ~/.cache/housedb/robots）。
  - 標準語意：User-agent 群組比對（找不到就用 '*' 群組）、
    最長的 Disallow 前置字串勝過 Allow、空 Disallow 等於放行、
    Crawl-delay 會解析但目前不使用。
  - 站點連不上或 robots.txt 回 404 → 放行，原因記錄在 log。
  - 判定為不允許時丟 RobotsBlockedError；crawl 會把該網址標記 paused、
    停用所屬種子，交人工決定——絕對不悄悄硬抓。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("housedb.robots")

DEFAULT_UA = "Mozilla/5.0 (compatible; housedb/1.0)"
CACHE_TTL = 24 * 3600          # robots.txt 快取 24 小時
FETCH_TIMEOUT = 10


class RobotsBlockedError(Exception):
    """網址被目標站點的 robots.txt 擋下。rule 是造成的規則原文。"""

    def __init__(self, url: str, rule: str):
        super().__init__(f"robots.txt 不允許抓取 {url}（{rule}）")
        self.url = url
        self.rule = rule


def default_cache_dir() -> Path:
    env = os.environ.get("HOUSEDB_ROBOTS_CACHE")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".cache" / "housedb" / "robots"


# ------------------------------------------------------------------ 解析

_RULE_RE = re.compile(r"^(allow|disallow|user-agent|crawl-delay)\s*:\s*(.*)$", re.I)


def parse_robots(text: str) -> dict:
    """解析 robots.txt → {"groups": [(uas, [(allow?, path)])], "crawl_delay": float|None}。

    依群組分組：連續的 User-agent 列加上一組 Allow/Disallow 規則算一個群組。
    """
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    current: tuple[list[str], list[tuple[bool, str]]] | None = None
    crawl_delay = None
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        m = _RULE_RE.match(line)
        if not m:
            continue
        key, value = m.group(1).lower(), m.group(2).strip()
        if key == "user-agent":
            # 「User-agent: xxx」之後才出現的規則才算這個群組；同群組可有多個 UA
            if current is None or current[1]:
                current = ([], [])
                groups.append(current)
            current[0].append(value.lower())
        elif key == "crawl-delay":
            try:
                crawl_delay = float(value)
            except ValueError:
                pass
        elif current is not None:
            current[1].append((key == "allow", value))
    return {"groups": groups, "crawl_delay": crawl_delay}


def _group_rules(groups, ua: str):
    """挑出適用於這個 UA 的群組規則：先找明確點名的群組，找不到才用 '*'。"""
    ua = (ua or "").lower()
    for uas, rules in groups:
        for token in uas:
            if token and token != "*" and (token in ua or ua in token):
                return rules
    for uas, rules in groups:
        if "*" in uas:
            return rules
    return None


def _matches(path: str, pattern: str) -> bool:
    """標準 robots 比對：前置字串；$ 結尾表示完全符合；* 是萬用字元。"""
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        return path == pattern[:-1]
    rx = "^" + re.escape(pattern.rstrip("$")).replace("\\*", ".*").replace("\\?", ".")
    return re.match(rx, path) is not None


def decide(rules, path: str) -> tuple[bool, str]:
    """回傳 (是否允許, 原因)。最長的前置字串勝出；空 Disallow 等於放行。"""
    best: tuple[int, bool, str] | None = None    # (長度, 是 Allow 嗎, 原文)
    for allow, pattern in rules or []:
        if not pattern:
            continue                              # 空 Disallow/Allow：不構成規則
        if not _matches(path, pattern):
            continue
        # 最長的勝出；同長度時 Allow 優先（慣例，比較保守的反面留給明確更長的 Disallow）
        if best is None or len(pattern) > best[0] or (len(pattern) == best[0] and allow and not best[1]):
            best = (len(pattern), allow, pattern)
    if best is None:
        return True, "沒有符合的規則"
    if best[1]:
        return True, f"Allow: {best[2]}"
    return False, f"Disallow: {best[2]}"


# ------------------------------------------------------------------ 閘道

class RobotsGate:
    """擷取前的 robots 閘道。allow(url) → (允許?, 原因)。

        gate = RobotsGate()                      # 預設開啟
        ok, reason = gate.allow(url)
    """

    def __init__(self, cache_dir: str | Path | None = None, ua: str = DEFAULT_UA,
                 enabled: bool = True):
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir else default_cache_dir()
        self.ua = ua
        self.enabled = enabled

    # -- robots.txt 取得與快取 ----------------------------------------

    def _cache_file(self, site: str) -> Path:
        return self.cache_dir / (hashlib.sha1(site.encode()).hexdigest()[:24] + ".json")

    def _fetch_robots(self, site: str) -> tuple[int | None, str | None]:
        """抓 site/robots.txt，回傳 (狀態碼, 內容)。連不上回 (None, None)。"""
        url = site + "/robots.txt"
        req = urllib.request.Request(url, headers={"User-Agent": self.ua})
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.status, resp.read(262_144).decode(charset, "replace")
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception as e:
            log.info("robots.txt 抓取失敗（%s）：%s", url, e)
            return None, None

    def _site_rules(self, site: str) -> dict | None:
        """這個站點的解析結果；None 代表拿不到（404 或連不上）。24 小時快取。"""
        cf = self._cache_file(site)
        try:
            if cf.exists() and time.time() - cf.stat().st_mtime < CACHE_TTL:
                entry = json.loads(cf.read_text(encoding="utf-8"))
                return entry["parsed"] if entry.get("parsed") is not None else None
        except (OSError, ValueError):
            pass
        status, text = self._fetch_robots(site)
        parsed = parse_robots(text) if text is not None else None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cf.with_suffix(".tmp")
            tmp.write_text(json.dumps({"site": site, "status": status, "parsed": parsed,
                                       "fetched_at": time.time()}), encoding="utf-8")
            tmp.replace(cf)
        except OSError:
            pass
        return parsed

    # -- 判定 ----------------------------------------------------------

    def allow(self, url: str) -> tuple[bool, str]:
        if not self.enabled:
            return True, "閘道已停用"
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return True, "不是 http(s) 網址"
        site = f"{parts.scheme}://{parts.netloc}"
        parsed = self._site_rules(site)
        if parsed is None:
            reason = "robots.txt 無法取得（404 或連線失敗），放行"
            log.info("%s：%s", site, reason)
            return True, reason
        rules = _group_rules(parsed["groups"], self.ua)
        if rules is None:
            return True, "robots.txt 沒有適用於這個 UA 的群組"
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        ok, why = decide(rules, path)
        reason = f"{site}：{why}"
        if not ok:
            log.warning("robots 擋下 %s（%s）", url, why)
        return ok, reason

    def check(self, url: str) -> None:
        """不允許時丟 RobotsBlockedError。"""
        ok, reason = self.allow(url)
        if not ok:
            raise RobotsBlockedError(url, reason.split("：", 1)[-1])
