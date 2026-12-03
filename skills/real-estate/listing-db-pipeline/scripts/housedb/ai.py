"""AI 重新解析：從保存的頁面快照中，找出固定欄位以外的資訊。

兩種用法：

1. Hermes 自己當解析模型（不需要另外的 API）：
     ai prepare <listing_id>        → 產生一份 Markdown，內含頁面文字、已有欄位、照片路徑、輸出格式
     attr set <listing_id> 鍵 值 --source ai --model <模型> --evidence "原文" --confidence 0.9
   Hermes 讀完 prepare 的內容，把找到的資訊逐筆寫回。

2. 批次呼叫 OpenAI 相容的 API（大量頁面時使用）：
     環境變數 HOUSEDB_LLM_BASE_URL、HOUSEDB_LLM_API_KEY、HOUSEDB_LLM_MODEL
     ai extract --listing 12 --listing 15 [--fields 管理費,車位,廁所開窗]
     ai extract --missing 車位 --limit 50   → 只處理還沒有「車位」屬性的頁面

每筆 AI 屬性都記錄：模型、依據的快照、信心、原文依據。人工（manual）屬性不會被 AI 覆蓋，
搜尋時三種來源都會用到；property show 依 manual → ai → parser 的順序列出。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from . import db

PAGE_TEXT_LIMIT = 15_000
MAX_BATCH_WITHOUT_CONFIRM = 20     # 超過這個數量的頁面要加 --yes，避免意外產生大量 API 費用

INSTRUCTIONS = """你是台灣房地產刊登資料的抽取器。只根據下方頁面內容回答，不要推測。

任務：{task}

輸出一個 JSON 物件，格式：
{{"attributes": [{{"key": "欄位名稱（台灣用語，簡短，例如：管理費、車位、廁所開窗、使用分區、臨路寬度）",
                  "value": "值（照原文，保留單位）",
                  "evidence": "頁面中的原文依據（30 字以內）",
                  "confidence": 0 到 1 的數字}}]}}

規則：
- 頁面上沒有提到的就不要輸出；不確定時 confidence 低於 0.5。
- 不要輸出經紀人、屋主的姓名、手機、LINE 等個人資料。
- 頁面中「推薦物件」「附近成交」「類似物件」等區塊是別的物件，不要當成這個物件的資訊。
- 價格寫原文（例如「2,088萬」），不要換算。"""

TASK_ALL = "找出這個物件所有具體的資訊，特別是下方「已有欄位」沒有的。"
TASK_FIELDS = "只找出這些欄位：{fields}。"


def _listing_context(conn, listing_id: int) -> dict:
    l = conn.execute("SELECT * FROM listing WHERE id=?", (listing_id,)).fetchone()
    if l is None:
        raise ValueError(f"銷售頁面 #{listing_id} 不存在")
    raw_id = db.latest_raw_id(conn, listing_id)
    snap = db.load_raw(conn, raw_id) if raw_id else {}
    attrs = db.listing_attrs(conn, listing_id)
    shot = conn.execute("SELECT screenshot_path FROM raw_page WHERE id=?", (raw_id,)).fetchone() if raw_id else None
    photos = [r[0] for r in conn.execute(
        """SELECT ph.path FROM listing_photo lp JOIN photo ph ON ph.id = lp.photo_id
           WHERE lp.listing_id=? ORDER BY lp.position""", (listing_id,))]
    return {"listing": dict(l), "raw_page_id": raw_id, "snap": snap, "attrs": attrs,
            "screenshot": shot[0] if shot else None, "photos": photos}


def _page_text(snap: dict) -> str:
    text = (snap.get("text") or "").strip()
    return text[:PAGE_TEXT_LIMIT] + ("\n…（以下省略）" if len(text) > PAGE_TEXT_LIMIT else "")


def prompt_for(ctx: dict, fields: list[str] | None = None) -> str:
    task = TASK_FIELDS.format(fields="、".join(fields)) if fields else TASK_ALL
    l = ctx["listing"]
    known = "\n".join(f"- {a['key']}：{a['value']}（{a['source']}）" for a in ctx["attrs"]) or "（無）"
    return (INSTRUCTIONS.format(task=task)
            + f"\n\n## 物件\n{l['source']}:{l['source_id']}　{l['title'] or ''}\n{l['url']}\n"
            + f"\n## 已有欄位\n{known}\n\n## 頁面內容\n{_page_text(ctx['snap'])}\n")


def prepare(conn, listing_id: int, fields: list[str] | None = None) -> str:
    """給 Hermes 讀的 Markdown：任務說明、頁面內容、截圖與照片路徑、寫回指令範例。"""
    ctx = _listing_context(conn, listing_id)
    dd = conn.data_dir
    media = []
    if ctx["screenshot"]:
        media.append(f"- 全頁截圖：{dd / ctx['screenshot']}")
    media += [f"- 照片 {i + 1}：{dd / p}" for i, p in enumerate(ctx["photos"][:20])]
    model_hint = "你的模型名稱"
    return (prompt_for(ctx, fields)
            + "\n## 圖片（需要時可以用看圖的工具檢查，例如格局圖、屋況）\n"
            + ("\n".join(media) if media else "（沒有保存圖片）")
            + "\n\n## 寫回方式\n每個屬性執行一次：\n"
            + f"`run.py attr set {listing_id} 鍵 值 --source ai --model {model_hint} "
            + f"--raw-page {ctx['raw_page_id']} --confidence 0.9 --evidence \"原文\"`\n")


# ------------------------------------------------------------------ OpenAI 相容 API

class LLMError(RuntimeError):
    pass


def _llm_config() -> tuple[str, str, str]:
    base = os.environ.get("HOUSEDB_LLM_BASE_URL", "").rstrip("/")
    key = os.environ.get("HOUSEDB_LLM_API_KEY", "")
    model = os.environ.get("HOUSEDB_LLM_MODEL", "")
    if not base or not model:
        raise LLMError("請設定 HOUSEDB_LLM_BASE_URL 與 HOUSEDB_LLM_MODEL（以及需要時的 HOUSEDB_LLM_API_KEY）")
    return base, key, model


def call_llm(prompt: str, timeout: int = 120) -> tuple[str, str]:
    base, key, model = _llm_config()
    body = json.dumps({"model": model, "temperature": 0,
                       "response_format": {"type": "json_object"},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(f"{base}/chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise LLMError(f"API 回應 HTTP {e.code}：{e.read()[:300]!r}") from e
    except urllib.error.URLError as e:
        raise LLMError(f"無法連線到 API：{e.reason}") from e
    try:
        return data["choices"][0]["message"]["content"], data.get("model") or model
    except (KeyError, IndexError) as e:
        raise LLMError(f"API 回應格式不符：{str(data)[:300]}") from e


def parse_llm_json(content: str) -> list[dict]:
    m = re.search(r"\{.*\}", content, re.S)
    if not m:
        raise LLMError("模型沒有回傳 JSON")
    obj = json.loads(m.group())
    items = obj.get("attributes") if isinstance(obj, dict) else None
    if not isinstance(items, list):
        raise LLMError("JSON 裡沒有 attributes 陣列")
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("key") and it.get("value") not in (None, ""):
            conf = it.get("confidence")
            out.append({"key": str(it["key"]), "value": str(it["value"]),
                        "evidence": (str(it.get("evidence") or ""))[:200] or None,
                        "confidence": float(conf) if isinstance(conf, (int, float)) else None})
    return out


_PHONE_RE = re.compile(r"09\d{2}[-\s]?\d{3}[-\s]?\d{3}|line\s*id", re.I)


def extract(conn, listing_ids: list[int], fields: list[str] | None = None) -> dict:
    """對每個銷售頁面呼叫一次模型，把結果寫進 listing_attr（source='ai'）。"""
    results, errors = [], []
    for lid in listing_ids:
        try:
            ctx = _listing_context(conn, lid)
            if not ctx["snap"]:
                raise LLMError("沒有保存的快照")
            content, model = call_llm(prompt_for(ctx, fields))
            items = parse_llm_json(content)
        except (LLMError, ValueError, KeyError, json.JSONDecodeError) as e:
            errors.append({"listing_id": lid, "error": str(e)})
            continue
        saved = 0
        for it in items:
            if _PHONE_RE.search(it["value"]):       # 模型不小心抽到個資時直接丟掉
                continue
            if fields and not any(f in it["key"] or it["key"] in f for f in fields):
                continue
            db.set_attr(conn, lid, it["key"], it["value"], source="ai", model=model,
                        raw_page_id=ctx["raw_page_id"], confidence=it["confidence"],
                        evidence=it["evidence"], commit=False)
            saved += 1
        db.refresh_doc(conn, lid)
        conn.commit()
        results.append({"listing_id": lid, "attributes": saved, "model": model})
    return {"processed": len(results), "results": results, "errors": errors}


def listings_missing(conn, key: str, limit: int, active_only: bool = True) -> list[int]:
    """還沒有某個屬性（任何來源）的銷售頁面，最新擷取的優先。"""
    return [r[0] for r in conn.execute(
        f"""SELECT l.id FROM listing l
            WHERE {'l.is_active = 1 AND' if active_only else ''}
                  NOT EXISTS (SELECT 1 FROM listing_attr a WHERE a.listing_id = l.id AND a.key LIKE ?)
                  AND EXISTS (SELECT 1 FROM raw_page r WHERE r.listing_id = l.id)
            ORDER BY l.last_seen DESC LIMIT ?""", (f"%{db.norm_key(key)}%", limit))]
