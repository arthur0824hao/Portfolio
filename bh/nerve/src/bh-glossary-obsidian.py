#!/usr/bin/env python3
"""bh glossary 的 Obsidian 層（PO-Heron r1660）。
來源：$WORK_ROOT/Obsidian/Main/知識/專業術語.md（總索引表）＋ 專業術語-*.md（領域頁，每個詞一個 ### 標題）。
比對詞條名、英文原名、別名與一句話（不分大小寫、忽略空白）；印詞條、英文、一句話、領域頁、我們的用法。
讀不到資料夾 → 印 UNVERIFIED 並 exit 3（不當成查無）；查無 → exit 1。"""
import os, re, sys
from pathlib import Path

def norm(s):
    return re.sub(r"\s+", "", s).lower()

def entries(root):
    out = {}
    idx = root / "專業術語.md"
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            if not line.startswith("| [["):
                continue
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            if len(cells) < 5:
                continue
            m = re.match(r"\[\[([^#\]]+)#([^\\\]|]+)", cells[0])
            if not m:
                continue
            page, term = m.group(1), m.group(2)
            out[(page, term)] = {"page": page, "term": term, "en": cells[1], "alias": cells[2], "line": cells[3], "use": ""}
    for p in sorted(root.glob("專業術語-*.md")):
        page = p.stem
        cur = None
        for line in p.read_text(encoding="utf-8").splitlines():
            h = re.match(r"^###\s+(.+?)\s*$", line)
            if h:
                cur = out.setdefault((page, h.group(1)), {"page": page, "term": h.group(1), "en": "", "alias": "", "line": "", "use": "", "_body": []})
                cur.setdefault("_body", [])
                continue
            if re.match(r"^#{1,2}\s", line):
                cur = None
                continue
            if cur is not None and line.strip():
                cur["_body"].append(line.strip())
                if line.startswith("我們的用法"):
                    cur["use"] = re.sub(r"^我們的用法(與注意)?\s*", "", line.strip())
    for e in out.values():
        body = e.pop("_body", [])
        if not e["en"] and body:
            e["en"] = body[0]
        if not e["line"] and len(body) > 1:
            e["line"] = body[1]
        e["_blob"] = norm(" ".join([e["term"], e["en"], e["alias"], e["line"]] + body))
        e["_names"] = {norm(x) for x in [e["term"], e["en"]] + re.split(r"[、，,／/]", e["alias"]) if x and x != "—"}
    return list(out.values())

def main(argv):
    q = norm(" ".join(argv))
    if not q:
        print("usage: bh-glossary-obsidian.py <詞>", file=sys.stderr); return 2
    root = Path(os.environ.get("BH_GLOSSARY_OBSIDIAN_DIR") or Path(os.environ.get("WORK_ROOT") or Path.home() / "Work") / "Obsidian/Main/知識")
    if not (root / "專業術語.md").exists():
        print("  UNVERIFIED：讀不到", root / "專業術語.md"); return 3
    es = entries(root)
    exact = [e for e in es if q in e["_names"]]
    part = [e for e in es if e not in exact and q in e["_blob"]]
    hits = (exact + part)[:5]
    for e in hits:
        print(f"  {e['term']}｜{e['en']}" + (f"｜別名 {e['alias']}" if e["alias"] and e["alias"] != "—" else ""))
        if e["line"]:
            print(f"    {e['line']}")
        if e["use"] and e["use"] != "—":
            print(f"    我們的用法：{e['use']}")
        print(f"    在 Obsidian.Main:知識/{e['page']}.md#{e['term']}")
    if len(exact + part) > 5:
        print(f"  …另有 {len(exact + part) - 5} 筆")
    return 0 if hits else 1

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
