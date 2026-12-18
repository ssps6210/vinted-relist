#!/usr/bin/env python3
"""把 christmas_copy.json（或指定的文案檔）套用到最新一版備份。

用法：python3 apply_copy.py [文案檔] [--dry-run]
- 每件商品用舊標題比對 match，必須剛好對到一條，否則不改並列出來
- 原始 data.json 會先存成 data.orig.json（已存在就不覆蓋）
"""
import json, re, shutil, sys
from pathlib import Path

BACKUP = Path("backup")
args = [a for a in sys.argv[1:] if not a.startswith("--")]
dry = "--dry-run" in sys.argv
copy = json.loads(Path(args[0] if args else "christmas_copy.json").read_text())["items"]

vers = sorted(d for d in BACKUP.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name))
if not vers:
    sys.exit("找不到版本化的備份（backup/<日期>/），請先跑 Phase 1")
ver = vers[-1]
print(f"套用到備份版本：{ver.name}{'（試跑，不寫入）' if dry else ''}\n")

used, problems = set(), []
for f in sorted(ver.glob("*/data.json")):
    d = json.loads(f.read_text())
    orig = f.with_name("data.orig.json")
    src_title = json.loads(orig.read_text())["title"] if orig.exists() else d["title"]
    hits = [i for i, c in enumerate(copy) if re.search(c["match"], src_title, re.I)]
    if len(hits) != 1:
        problems.append(f"  ✗ [{f.parent.name}] {src_title}  → 對到 {len(hits)} 條")
        continue
    c = copy[hits[0]]; used.add(hits[0])
    print(f"  ✓ [{f.parent.name}] {src_title[:55]}\n      → {c['title']}  ({len(c['description'])} 字)")
    if not dry:
        if not orig.exists():
            shutil.copy(f, orig)
        d["title"], d["description"] = c["title"], c["description"]
        d.pop("truncated", None)
        f.write_text(json.dumps(d, ensure_ascii=False, indent=2))

unused = [copy[i]["title"] for i in range(len(copy)) if i not in used]
if problems:
    print("\n無法套用（請檢查 match）：\n" + "\n".join(problems))
if unused:
    print("\n沒用到的文案（可能這件已售出或改名）：\n" + "\n".join("  • " + t for t in unused))
