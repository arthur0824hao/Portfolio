#!/usr/bin/env python3
"""claim-lint（PO-Heron r1692）：GLOBAL 裡宣告系統會自己做的事，檢查書要有 claim 指到它的 R131L 編號。
用法：claim-lint.py [--harness DIR] [--init-exempt]
  沒配探針、也不在 books/檢查書/claims-exempt.yaml 的宣告 → CLAIM_LINT FAIL（harness-mirror 發版前跑，FAIL 就不發版）。
  --init-exempt 把目前沒配的全部寫進 exempt（標「待補探針」），只在第一次上線用。
"""
import argparse, os, re, sys
from pathlib import Path
import yaml

W = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
KEY = re.compile(r"會自動|自動(喚醒|接任|移|同步|轉移|產生)|照常|不斷線|每\s*\d+\s*(秒|分)|常駐|自起|哨兵|不綁定任何機器|不能讓任何 BH 功能停")
RID = re.compile(r"R131L\d+")
MODULE_INDEX = re.compile(r"全文在 `(?:L1/)?GLOBAL/modules/[^/`]+\.md`")


# A prohibition describes work we must avoid, not a claim that a daemon exists.
SCAN_PROHIBITION = re.compile(r"不為[^，；。\n]{1,12}另起常駐掃描")


def is_runtime_claim(line):
    return KEY.search(SCAN_PROHIBITION.sub("", line)) is not None


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--harness", default=str(W / "Obsidian/BH/Harness")); ap.add_argument("--init-exempt", action="store_true")
    a = ap.parse_args()
    global_path = Path(a.harness) / "GLOBAL/GLOBAL.md"
    g = [line for line in global_path.read_text(encoding="utf-8").splitlines()
         if not MODULE_INDEX.search(line)]
    # r1685（Arthur 12-07 04:08 第一性原理代謝）：條文搬到 GLOBAL/modules/ 後一樣要配探針；索引行不是條文，條文在模組裡照查。
    for mf in sorted((Path(a.harness) / "GLOBAL/modules").glob("*.md")):
        g += mf.read_text(encoding="utf-8").splitlines()
    book = W / "Obsidian/BH/books/檢查書"
    checks = yaml.safe_load((book / "checks.yaml").read_text(encoding="utf-8")).get("checks", [])
    claimed = {c for ch in checks for c in (ch.get("claim") or [])}
    ef = book / "claims-exempt.yaml"
    ex = (yaml.safe_load(ef.read_text(encoding="utf-8")) or {}).get("exempt", {}) if ef.exists() else {}
    miss = []
    for n, l in enumerate(g, 1):
        if not l.lstrip().startswith("- ") or not is_runtime_claim(l):
            continue
        ids = RID.findall(l[:200])
        key = ids[0] if ids else "L%d:%s" % (n, l.strip()[2:24])
        if ids and any(i in claimed for i in ids):
            continue
        # r1700：沒有 R131L 編號的條以「L<行號>:<開頭>」當鍵，插入新條會讓行號整段位移；改以開頭文字比對（行號只當提示）。
        head = l.strip()[2:24]
        if key in ex or (not ids and ("L%d" % n in claimed or any(k.startswith("L") and k.split(":", 1)[-1] == head for k in list(ex) + list(claimed)))):
            continue
        miss.append((n, key, l.strip()[2:60]))
    if a.init_exempt and miss:
        for n, key, t in miss:
            ex[key] = {"line": n, "text": t, "reason": "待補探針（12-06 盤點時未配；School-Heron 清單外或屬席位行為）"}
        ef.write_text("# claim-lint 豁免：每條寫理由；待補探針的要在 panel 看得到數量，補上 claim 後刪掉這條。\n" + yaml.safe_dump({"exempt": ex}, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
        print("CLAIM_LINT INIT exempt=%d" % len(miss)); return 0
    pend = sum(1 for v in ex.values() if str(v.get("reason", "")).startswith("待補"))
    for n, key, t in miss:
        print('{"clause": "CLAIM_NO_PROBE", "line": %d, "id": "%s", "text": "%s"}' % (n, key, t.replace('"', "'")))
    print("CLAIM_LINT %s missing=%d claimed=%d exempt_pending=%d" % ("FAIL" if miss else "PASS", len(miss), len(claimed), pend))
    return 1 if miss else 0


if __name__ == "__main__":
    sys.exit(main())
