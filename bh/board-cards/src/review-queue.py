#!/usr/bin/env python3
"""待審帳（PO-Heron r1662）。Arthur 2026-12-03 G-side 暫停期間卡上：「全部標待審即可  要有機制讓G知道要審哪些」。
帳在 <WORK>/Obsidian/BH/agent/review-queue/G-PENDING.jsonl（三台同步）；一行一筆，只追加不改寫：
  add   ：寫的席位登記一筆待審（審查席、類別、指向、摘要）
  close ：審查席審完登記結果（放行／退件＋理由）；同 id 的最後一筆決定狀態
  list  ：列出某審查席還沒審完的件（panel head 也讀這個）
用法：
  review-queue.py add --writer PO-Heron --reviewer PO-Goose --kind integration --ref BH.Github@461ec8916026 --summary "…"
  review-queue.py list --reviewer PO-Goose [--json]
  review-queue.py close --id <id> --reviewer PO-Goose --verdict pass|hold --note "…" """
import argparse, datetime, hashlib, json, os, sys
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
LEDGER = WORK / "Obsidian/BH/agent/review-queue/G-PENDING.jsonl"


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def rows(ledger=None):
    p = Path(ledger or LEDGER)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def pending(reviewer=None, ledger=None):
    state = {}
    for r in rows(ledger):
        if r.get("op") == "add":
            state[r["id"]] = dict(r, status="pending")
        elif r.get("op") == "close" and r["id"] in state:
            state[r["id"]].update(status=r["verdict"], closed_at=r["at"], closed_by=r["reviewer"], note=r.get("note", ""))
    return [r for r in state.values() if r["status"] != "pass" and (reviewer is None or r["reviewer"] == reviewer)]


def append(rec, ledger=None):
    p = Path(ledger or LEDGER)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("op", choices=["add", "list", "close"])
    ap.add_argument("--writer"); ap.add_argument("--reviewer"); ap.add_argument("--kind")
    ap.add_argument("--ref"); ap.add_argument("--summary"); ap.add_argument("--id")
    ap.add_argument("--verdict", choices=["pass", "hold"]); ap.add_argument("--note", default="")
    ap.add_argument("--json", action="store_true"); ap.add_argument("--ledger")
    a = ap.parse_args(argv)
    if a.op == "add":
        if not (a.writer and a.reviewer and a.kind and a.ref and a.summary):
            ap.error("add 要有 --writer --reviewer --kind --ref --summary")
        rid = hashlib.sha256((a.ref + "|" + a.reviewer).encode()).hexdigest()[:12]
        if any(r["id"] == rid for r in pending(None, a.ledger)):
            print(json.dumps({"id": rid, "state": "ALREADY_PENDING"}, ensure_ascii=False)); return 0
        rec = {"op": "add", "id": rid, "at": now(), "writer": a.writer, "reviewer": a.reviewer,
               "kind": a.kind, "ref": a.ref, "summary": a.summary}
        append(rec, a.ledger); print(json.dumps(rec, ensure_ascii=False)); return 0
    if a.op == "close":
        if not (a.id and a.reviewer and a.verdict):
            ap.error("close 要有 --id --reviewer --verdict")
        _hit = [r for r in pending(None, a.ledger) if r["id"] == a.id]
        if not _hit:
            print("沒有這筆待審：" + a.id, file=sys.stderr); return 1
        if _hit[0]["reviewer"] != a.reviewer:
            # r1671（PO-Goose 43ab23d94526）：只有登記時的審查席能關
            print("這筆的審查席是 " + _hit[0]["reviewer"] + "，" + a.reviewer + " 不能關：" + a.id, file=sys.stderr); return 3
        rec = {"op": "close", "id": a.id, "at": now(), "reviewer": a.reviewer, "verdict": a.verdict, "note": a.note}
        append(rec, a.ledger); print(json.dumps(rec, ensure_ascii=False)); return 0
    items = pending(a.reviewer, a.ledger)
    if a.json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
    else:
        for r in items:
            print(r["id"], r["status"], r["kind"], r["ref"], "｜", r["summary"], "（" + r["writer"] + " " + r["at"][:16] + "）")
        print("待審", len(items), "件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
