#!/usr/bin/env python3
"""把 BH 私人庫裡選定的原始碼與文檔，去識別化後寫到 bh/<子系統>/src 與 bh/<子系統>/docs。

清單在 tools/bh_export.json（路徑相對於 WORK_ROOT；@H/ 開頭指 Harness 現行版；~/ 開頭指該節點的家目錄）。
每次整個重建 src/ 與 docs/：清單刪掉的檔，下一次同步就從公開庫消失。
每個檔都先換代稱（bh_sync.rewrite），再過掃描（bh_sync.clean 加上本檔的額外規則與私有姓名清單）；
有一條命中，那個檔就不寫出，只在 bh/<子系統>/FILES.md 記「略過」與命中的規則名，不記內容。

私有姓名清單放在公開庫外：~/.config/bh/portfolio-private-names.txt（一行一個名字或 regex），
沒有這個檔就只用通用規則。
"""
import glob
import json
import os
import re
import shutil
from pathlib import Path

MAX_BYTES = 200_000  # 太大的檔多半是資料或產物，不是給人讀的原始碼
TEXT_EXT = {".py", ".sh", ".md", ".json", ".yaml", ".yml", ".toml", ".txt", ".js", ".ts", ".css", ".html"}

EXTRA = {
    "secret-assign": r"(?i)\b(pass(word|wd)?|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b\s*[:=]\s*['\"]?(?!<|\$\{|os\.environ|None|null|''|\"\")[A-Za-z0-9_\-./+=]{8,}",
    "bearer": r"(?i)\bbearer\s+[A-Za-z0-9_\-.=]{16,}",
    "email": r"\b[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    "jwt": r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "student-id": r"\b\d{8,9}\b(?=.*(學號|student))",
    "discord-id": r"(?i)discord[^\n]{0,80}\b\d{17,20}\b",
    "cloudflare-tunnel-id": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
}
NAMES_FILE = Path.home() / ".config/bh/portfolio-private-names.txt"


def _names():
    if not NAMES_FILE.exists():
        return []
    out = []
    for line in NAMES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(re.compile(line))
    return out


def scan(text, base_clean):
    hits = set(base_clean(text))
    for k, v in EXTRA.items():
        if re.search(v, text):
            hits.add(k)
    if any(r.search(text) for r in _names()):
        hits.add("private-name")  # 不說是哪個名字
    return sorted(hits)


def expand(work, harness_cur, pat):
    if pat.startswith("@H/"):
        base, rel = harness_cur, pat[3:]
    elif pat.startswith("~/"):  # 不在 Work 底下的安裝目錄（例如 ~/.local/share/<服務>），只列明確的檔，不要整個目錄
        base, rel = Path.home(), pat[2:]
    else:
        base, rel = work, pat
    files = sorted(Path(p) for p in glob.glob(str(base / rel)) if os.path.isfile(p))
    return [(f, f.relative_to(base)) for f in files]


def first_line(text, suffix):
    if suffix == ".py":
        m = re.search(r'^\s*(?:#![^\n]*\n)?(?:#[^\n]*\n)*\s*[rubf]*("""|\'\'\')\s*(.+?)\s*$', text, re.M)
        if m:
            return m.group(2).strip()
    for line in text.splitlines():
        s = line.strip().lstrip("#").strip()
        if s and not s.startswith(("!", "{", "[", "-*-", "set -", "import ", "from ")):
            return s[:120]
    return ""


def export(out_root, work, harness_cur, rewrite, base_clean, spec_path):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    owners = {s: o for o, subs in spec.get("owners", {}).items() for s in subs}
    report = {}
    for sub, cfg in spec.get("subsystems", {}).items():
        root = Path(out_root) / "bh" / sub
        rows, skipped = [], []
        for kind in ("src", "docs"):
            dest_root = root / kind
            if dest_root.exists():
                shutil.rmtree(dest_root)
            for pat in cfg.get(kind, []):
                for f, rel in expand(work, harness_cur, pat):
                    name = rel.name
                    if f.suffix not in TEXT_EXT:
                        skipped.append((f"{kind}/{name}", "非文字檔"))
                        continue
                    if f.stat().st_size > MAX_BYTES:
                        skipped.append((f"{kind}/{name}", "超過 200 KB"))
                        continue
                    try:
                        text = f.read_text(encoding="utf-8")
                    except (UnicodeDecodeError, OSError):
                        skipped.append((f"{kind}/{name}", "讀不到"))
                        continue
                    text = rewrite(text)
                    hits = scan(text, base_clean)
                    if hits:
                        skipped.append((f"{kind}/{name}", "掃描命中：" + "、".join(hits)))
                        continue
                    # 攤平成一層，避免把私人庫的目錄結構帶出去；同名就加上一層目錄名
                    out_name = name if not (dest_root / name).exists() else f"{rel.parent.name}-{name}"
                    (dest_root).mkdir(parents=True, exist_ok=True)
                    (dest_root / out_name).write_text(text, encoding="utf-8")
                    rows.append((kind, out_name, text.count("\n") + 1, first_line(text, f.suffix)))
        md = [f"# {sub}｜原始碼與文檔清單（自動產生）", "",
              f"由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。"
              f"負責席位：{owners.get(sub, '未指定')}。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。", ""]
        if rows:
            md += ["| 類別 | 檔案 | 行數 | 說明 |", "|---|---|---:|---|"]
            md += [f"| {k} | [{n}](./{k}/{n}) | {l} | {d.replace('|', '／')} |" for k, n, l, d in rows]
        else:
            md += ["這一區目前沒有可公開的檔案。"]
        if skipped:
            md += ["", f"這次沒有公開 {len(skipped)} 個檔（只列檔名與原因，不列內容）：", ""]
            md += [f"- `{n}`：{why}" for n, why in skipped]
        text = "\n".join(md) + "\n"
        text = rewrite(text)
        if not scan(text, base_clean):
            (root).mkdir(parents=True, exist_ok=True)
            (root / "FILES.md").write_text(text, encoding="utf-8")
        report[sub] = {"exported": len(rows), "skipped": len(skipped)}
    return report
