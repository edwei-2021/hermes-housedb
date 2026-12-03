#!/usr/bin/env python3
"""檢查 SKILL.md 是否符合 Hermes Agent 的載入規則與撰寫慣例。

規則依據 NousResearch/hermes-agent 原始碼（2026-12 版本）重新實作，未匯入 Hermes 本身：
  - tools/skill_manager_tool.py  _validate_frontmatter：硬性規則（違反時無法建立或修改 skill）
  - tools/skill_linter.py        lint 規則：建議性質
  - agent/skill_utils.py         SKILL_PROMPT_DESC_LIMIT = 60：skill 索引顯示 description 的字元數

用法：
  python3 tools/validate_skills.py skills/real-estate
結束碼：0 = 沒有錯誤（可能有警告）；1 = 有錯誤
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # PyYAML 不在時用簡易解析，只檢查頂層鍵
    yaml = None

DESC_INDEX_LIMIT = 60          # skills.index_desc_limit 預設值；可在 config.yaml 調高到 1024
DESC_HARD_LIMIT = 1024
CONTENT_HARD_LIMIT = 100_000
BODY_SOFT_LIMIT = 24_000
MAX_REFERENCE_FILES = 60
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
SHELL_UTILS = {"grep": "search_files", "rg": "search_files", "cat": "read_file", "head": "read_file",
               "tail": "read_file", "sed": "patch", "awk": "patch", "find": "search_files", "ls": "search_files"}
MARKETING = ("powerful", "comprehensive", "seamless", "advanced", "cutting-edge",
             "state-of-the-art", "revolutionary", "robust")
FORBIDDEN_FILES = ("README.md", "CHANGELOG.md", "install.sh", ".env", ".env.example", ".gitignore")
VALID_PLATFORMS = {"linux", "macos", "windows", "darwin"}
TEMPLATE_VAR_RE = re.compile(r"\$\{([A-Z_]+)\}")
KNOWN_TEMPLATE_VARS = {"HERMES_SKILL_DIR", "HERMES_SESSION_ID"}


def split_frontmatter(content: str):
    content = content.removeprefix("﻿")
    if not content.startswith("---"):
        return None, content, "SKILL.md 必須以 YAML frontmatter（---）開頭"
    m = re.search(r"\n---\s*\n", content[3:])
    if not m:
        return None, content, "frontmatter 沒有結尾的 ---"
    raw = content[3:m.start() + 3]
    body = content[m.end() + 3:]
    if yaml:
        try:
            fm = yaml.safe_load(raw)
        except yaml.YAMLError as e:
            return None, body, f"YAML 解析錯誤：{e}"
        if not isinstance(fm, dict):
            return None, body, "frontmatter 必須是 YAML mapping"
    else:
        fm = {}
        for line in raw.splitlines():
            if ":" in line and not line.startswith((" ", "\t", "-")):
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip()
    return fm, body, None


def check(skill_md: Path) -> tuple[list[str], list[str]]:
    errors, warns = [], []
    skill_dir = skill_md.parent
    content = skill_md.read_text(encoding="utf-8")
    if len(content) > CONTENT_HARD_LIMIT:
        errors.append(f"SKILL.md 有 {len(content):,} 字元，超過上限 {CONTENT_HARD_LIMIT:,}")
    fm, body, err = split_frontmatter(content)
    if err:
        return [err], warns

    # --- 硬性規則
    for key in ("name", "description"):
        if key not in fm:
            errors.append(f"frontmatter 缺少 {key}")
    if not body.strip():
        errors.append("frontmatter 之後沒有內容")
    name = str(fm.get("name", "")).strip()
    desc = str(fm.get("description", "")).strip().strip("'\"")
    if len(desc) > DESC_HARD_LIMIT:
        errors.append(f"description {len(desc)} 字元，超過上限 {DESC_HARD_LIMIT}")
    if name and not NAME_RE.fullmatch(name):
        errors.append(f"name '{name}' 只能用小寫英文、數字、連字號、底線")
    if name and name != skill_dir.name:
        errors.append(f"name '{name}' 和目錄名稱 '{skill_dir.name}' 不一致")

    # --- 建議規則
    if len(desc) > DESC_INDEX_LIMIT:
        warns.append(f"description {len(desc)} 字元；skill 索引預設只顯示前 {DESC_INDEX_LIMIT} 字元")
    if not desc.endswith(("。", ".")):
        warns.append("description 建議以句號結尾")
    hits = [w for w in MARKETING if re.search(rf"\b{re.escape(w)}\b", desc.lower())]
    if hits:
        warns.append(f"description 有行銷用語 {hits}")
    for key in ("version", "author", "license"):
        if key not in fm:
            warns.append(f"frontmatter 缺少 {key}")
    hermes = (fm.get("metadata") or {}).get("hermes") if isinstance(fm.get("metadata"), dict) else None
    if not isinstance(hermes, dict) or "tags" not in hermes:
        warns.append("缺少 metadata.hermes.tags")
    plats = fm.get("platforms")
    if plats:
        bad = [p for p in (plats if isinstance(plats, list) else [plats]) if str(p).lower() not in VALID_PLATFORMS]
        if bad:
            warns.append(f"platforms 有無法辨識的值 {bad}")
    if len(body) > BODY_SOFT_LIMIT:
        warns.append(f"內文 {len(body):,} 字元，建議 {BODY_SOFT_LIMIT:,} 以內，細節移到 references/")
    prose = re.sub(r"```.*?```", "", body, flags=re.S)
    for util, tool in SHELL_UTILS.items():
        if re.search(rf"`{re.escape(util)}`", prose):
            warns.append(f"內文以 `{util}` 指稱 shell 工具，建議改用 Hermes 原生工具 {tool}")
    if not re.search(r"^#+\s+When to [Uu]se", body, re.M):
        warns.append("缺少 '## When to Use' 段落")
    for m in sorted(set(re.findall(r"(?:references|templates|assets|examples)/[\w./-]+", body))):
        if "*" in m or m.endswith("/"):
            continue
        if not (skill_dir / m).exists():
            warns.append(f"內文引用了 {m}，但檔案不存在")
    for var in set(TEMPLATE_VAR_RE.findall(body)) - KNOWN_TEMPLATE_VARS:
        warns.append(f"${{{var}}} 不是 Hermes 會替換的模板變數")
    for f in FORBIDDEN_FILES:
        if (skill_dir / f).exists():
            warns.append(f"skill 目錄內不應放 {f}")
    refs = skill_dir / "references"
    if refs.is_dir() and sum(1 for _ in refs.rglob("*.md")) > MAX_REFERENCE_FILES:
        warns.append(f"references/ 超過 {MAX_REFERENCE_FILES} 個檔案")

    # --- 本套件額外檢查：related_skills 指向的 skill 要存在於同一分類
    for rel in (hermes or {}).get("related_skills", []) or []:
        if not (skill_dir.parent / rel / "SKILL.md").exists():
            warns.append(f"related_skills 的 {rel} 不在同一分類目錄下")
    for m in set(re.findall(r"\$\{HERMES_SKILL_DIR\}/\.\./([\w-]+)", body)):
        if not (skill_dir.parent / m).is_dir():
            errors.append(f"引用了 ../{m}，但同一分類下沒有這個 skill")
    return errors, warns


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "skills")
    files = sorted(root.rglob("SKILL.md"))
    if not files:
        print(f"在 {root} 找不到 SKILL.md")
        return 1
    total_err = 0
    for f in files:
        errors, warns = check(f)
        total_err += len(errors)
        fm, body, _ = split_frontmatter(f.read_text(encoding="utf-8"))
        desc = str((fm or {}).get("description", ""))
        status = "FAIL" if errors else ("WARN" if warns else "OK")
        print(f"[{status}] {f.parent.name}  (description {len(desc)} 字元，內文 {len(body):,} 字元)")
        for e in errors:
            print(f"    錯誤：{e}")
        for w in warns:
            print(f"    警告：{w}")
    if yaml is None:
        print("（未安裝 PyYAML，frontmatter 只做簡易解析）")
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
