#!/usr/bin/env python3
"""把 BH 私人庫的現況，去識別化後同步到 bh/live/。

在 BH 主機上由排程執行（見 tools/bh_sync.md）：
    WORK_ROOT=~/Work python3 tools/bh_sync.py <portfolio 根目錄>

做四件事：
1. 從私人庫算出統計數字（規則版本、P&R、被擋動作、規則對齊、tracker），寫成 bh/live/STATS.md 與 stats.json。
2. 把選定的公開條文（IR 與 sk-router）照抄到 bh/live/，抄之前把主機名、路徑、網域換成代稱。
3. 每個輸出檔都跑 tools/sanitize_check.py 的規則；有一條命中，該檔就不寫出，並在 STATS.md 註明。

4. 依 tools/bh_export.json 把各子系統的原始碼與文檔寫到 bh/<子系統>/src、docs（見 tools/bh_export.py）。

只讀私人庫，只寫 bh/。git 提交與推送由外層的 bh_sync.sh 做。
"""
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sanitize_check  # noqa: E402
import bh_export  # noqa: E402

TZ = timezone(timedelta(hours=8))
WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
HARNESS = WORK / "Obsidian/BH/Harness"
CUR = HARNESS / "current"

# 照抄的條文：只挑跟主機、帳號、第三方無關的通用做法。
PUBLIC_IR = [
    "act-first", "fix-at-source", "bounded-read", "rule-conflict-propose",
    "module-ownership", "experiment-clean-start", "one-worktree-per-id",
]

# 代稱：左邊的樣式換成右邊的字。順序有意義，長的先換。
REWRITE = [
    (r"/share/nas\d+/[A-Za-z0-9_]+/Work", "<WORK_ROOT>"),
    (r"/datas/store\d+/[A-Za-z0-9_]+/Work", "<WORK_ROOT>"),
    (r"/home/[a-z0-9_]+/", "~/"),
    (r"[A-Z]:\\+Work", "<WORK_ROOT>"),
    (r"\\\\wsl[^\s`]*", "<WSL_PATH>"),
    (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<IP>"),
    (r"\b(?:\d{1,3}\.){2,3}[xX*]\b", "<IP>"),
]


# 主機名、網域這類代稱規則本身就是私人資訊，放在公開庫外的 ~/.config/bh/portfolio-private-rules.json；
# 沒有那個檔就整個不跑（寧可不同步，也不能漏換）。
REWRITE += [tuple(x) for x in sanitize_check.PRIVATE.get("rewrite", [])]


def rewrite(text):
    for pat, rep in REWRITE:
        text = re.sub(pat, rep, text)
    return text


def clean(text):
    """回傳命中的規則名稱；空集合才可以公開。"""
    rx = {k: re.compile(v) for k, v in sanitize_check.PATTERNS.items()}
    return sorted({k for line in text.splitlines() for k, r in rx.items() if r.search(line)})


def count_lines(path, pat):
    try:
        return sum(1 for line in open(path, encoding="utf-8") if re.search(pat, line))
    except OSError:
        return 0


def stats(prev=None):
    """缺來源的那一段沿用上一次的數字（例如規則對齊紀錄只在跑檢查的節點上）。"""
    prev = prev or {}
    s = {}
    cur = json.load(open(HARNESS / "current.json", encoding="utf-8"))
    rev_dir = HARNESS / "revisions"
    revs = [p for p in rev_dir.iterdir() if p.is_dir()] if rev_dir.is_dir() else []
    glob = (CUR / "GLOBAL/GLOBAL.md").read_text(encoding="utf-8")
    s["harness"] = {
        "revision": str(cur.get("revision", ""))[:12],
        "revisions_kept": len(revs),
        "global_rule_tags": len(set(re.findall(r"R131L\d+", glob))),
        "global_lines": glob.count("\n"),
        "ir_rules": len(list((CUR / "GENERAL/IR").glob("*.md"))),
        "contracts": len([p for p in (CUR / "CONTRACTS").iterdir() if p.is_file()]),
    }

    seats, rows, status = 0, 0, {"open": 0, "handed_over": 0, "resolved": 0, "other": 0}
    for pr in sorted((WORK / "Obsidian/BH/agent").glob("*/PR.md")):
        seats += 1
        for line in open(pr, encoding="utf-8"):
            if not re.match(r"\|\s*P&R-", line):
                continue
            rows += 1
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            st = next((c for c in reversed(cells) if c.startswith(("open", "已交", "已解", "done"))), "")
            if st.startswith("open"):
                status["open"] += 1
            elif st.startswith("已交"):
                status["handed_over"] += 1
            elif st:
                status["resolved"] += 1
            else:
                status["other"] += 1
    s["p_and_r"] = {"ledgers": seats, "entries": rows, **status}

    bl = WORK / ".bh/Loom&Weave/blocked-looms"
    if not bl.is_dir() and "blocked_actions" in prev:
        s["blocked_actions"] = prev["blocked_actions"]
    else:
        s["blocked_actions"] = {
            "released": count_lines(bl / "RELEASED.jsonl", r"\S"),
            "declined": len(list((bl / "declined").glob("*.zip"))) if (bl / "declined").is_dir() else 0,
            "waiting": len(list(bl.glob("*.zip"))) if bl.is_dir() else 0,
        }

    runs = pushed = 0
    log = WORK / ".bh/state/harness-guard.jsonl"
    if not log.exists() and "rule_sync" in prev:
        s["rule_sync"] = prev["rule_sync"]
    else:
        for line in (open(log, encoding="utf-8") if log.exists() else []):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            runs += 1
            pushed += sum(1 for p in (d.get("peers") or {}).values() if p.get("pushed"))
        s["rule_sync"] = {"checks": runs, "auto_pushed": pushed}

    reg = json.load(open(CUR / "CONTRACTS/DOMAIN-REGISTRY.json", encoding="utf-8"))
    doms = reg.get("domains") or []
    s["tracker"] = {
        "worlds": sorted({d.get("world", "") for d in doms if d.get("world")}),
        "domains": len(doms),
    }
    return s


STATS_MD = """# BH 現況（自動產生）

這一頁由 [tools/bh_sync.py](../../tools/bh_sync.py) 每天從私人庫重算，不手改。最後更新：{at}（UTC+8）。

| 項目 | 數字 | 說明 |
|---|---|---|
| 規則版本 | `{h[revision]}` | 目前選用的 Harness 版本；保留中的歷史版本 {h[revisions_kept]} 個 |
| 全域規則 | {h[global_rule_tags]} 條 | 每條有編號（R131L…），對應一次 Arthur 的指示或一次重複出現的錯誤 |
| 個別規則（IR） | {h[ir_rules]} 份 | 一條一檔，注入每個席位；[節錄](./harness/) |
| 契約 | {h[contracts]} 份 | 工作包格式、看板、被擋動作等交接約定 |
| P&R 帳 | {p[entries]} 筆，{p[ledgers]} 本 | 每個席位一本；處理中 {p[open]}、已交給別席 {p[handed_over]}、已解決 {p[resolved]}、舊格式未標狀態 {p[other]} |
| 被擋的動作 | 放行 {b[released]}、不放行 {b[declined]}、待審 {b[waiting]} | 見 [blocked-action](../blocked-action/README.md) |
| 規則對齊 | 檢查 {r[checks]} 次，自動補上 {r[auto_pushed]} 次 | 三台主機的規則版本落後就自動推新版 |
| Tracker | {t[domains]} 個 domain | world：{worlds} |

{skipped}"""


def _require_private():
    if not sanitize_check.PRIVATE:
        sys.exit("bh_sync: 找不到 ~/.config/bh/portfolio-private-rules.json，停止同步")


def main(out_root):
    live = Path(out_root) / "bh/live"
    (live / "harness").mkdir(parents=True, exist_ok=True)
    skipped = []

    def emit(rel, text, source):
        text = rewrite(text)
        hits = clean(text)
        if hits:
            skipped.append(f"{source}（{', '.join(hits)}）")
            return
        (live / rel).parent.mkdir(parents=True, exist_ok=True)
        (live / rel).write_text(text, encoding="utf-8")

    for name in PUBLIC_IR:
        src = CUR / "GENERAL/IR" / f"{name}.md"
        if src.exists():
            emit(f"harness/{name}.md", src.read_text(encoding="utf-8"), f"IR/{name}")
    router = HARNESS / "sk-router/SKILL.md"
    if router.exists():
        emit("skills/sk-router.md", router.read_text(encoding="utf-8"), "sk-router")

    prev_path = live / "stats.json"
    prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else {}
    s = stats(prev)
    (live / "stats.json").write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    note = ("以下來源這次有命中掃描規則，沒有寫出：" + "；".join(skipped)) if skipped else ""
    md = STATS_MD.format(
        at=datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        h=s["harness"], p=s["p_and_r"], b=s["blocked_actions"], r=s["rule_sync"], t=s["tracker"],
        worlds="、".join(s["tracker"]["worlds"]) or "（無）", skipped=note,
    )
    emit("STATS.md", md, "STATS")
    exp = bh_export.export(out_root, WORK, CUR, rewrite, clean, Path(__file__).resolve().parent / "bh_export.json")
    print(json.dumps({"skipped": skipped, "stats": s, "export": exp}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    _require_private()
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
