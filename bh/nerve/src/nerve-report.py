#!/usr/bin/env python3
"""nerve-report — the reporting half of the W22Execute Q3 帳本 (Woodpecker-22 Q3=A: caller+exit+nerve-report,
月報 + attention-report 成體檢雙表).

Aggregates the EXISTING invocation ledger .bh/sentinel-log/bh-routed.jsonl ({ts, routed, cmd}) into a monthly
nerve 体检 — no dispatcher change, read-only. Two tables:
  1. usage      : real `bh <nerve>` calls (routed=subcommand) ranked by count — what the body actually leans on.
  2. attention  : (a) high-frequency routed=script-auto basenames = un-registered hot scripts that maybe SHOULD
                  be nerves; (b) registered nerves with ZERO calls this month = candidate dead nerves.

LIMIT (honest): the ledger currently records {ts, routed, cmd} only — NO caller (which agent) and NO exit code,
because bh-router.sh `exec`s the target (process is replaced → the router never regains control to read $?).
Adding caller+exit needs converting the router from exec-passthrough to run-capture-relog — a HIGH-BLAST change
to the universal dispatcher every agent hits (Aster-coordination gated, like the block-closure write-gate). Until
then the exit-failure dimension of the 体检 (which nerves error most) is unavailable; this report covers usage +
registration-hygiene, which the existing data fully supports.

  bh nerve-report [--month YYYY-MM] [--top N] [--json]
"""
from __future__ import annotations
import argparse, json, os, time
from collections import Counter
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
LEDGER = WORK / ".bh/sentinel-log/bh-routed.jsonl"
REGISTRY = WORK / ".bh/registry/bh-subcommands.yaml"


def _nerve_name(routed: str, cmd: str) -> str:
    cmd = (cmd or "").strip()
    if not cmd:
        return ""
    first = cmd.split()[0]
    if routed in ("script-auto", "single"):
        return os.path.basename(first)          # a path → its basename
    if routed in ("subcommand", "compound"):
        return first                            # `bh <nerve> args` → the nerve token
    return os.path.basename(first)


def _registered_nerves() -> set[str]:
    try:
        import yaml
        data = yaml.safe_load(REGISTRY.read_text(encoding="utf-8")) or {}
    except Exception:
        return set()
    entries = data.get("entries") or data.get("subcommands") or []
    return {str(e.get("name")) for e in entries if isinstance(e, dict) and e.get("name")}


def build(month: str, top: int) -> dict:
    subcmd: Counter = Counter()
    script_auto: Counter = Counter()
    total = 0
    prefixes = (f'"ts":"{month}', f'"ts": "{month}')
    try:
        with LEDGER.open(encoding="utf-8") as fh:
            for line in fh:
                if not any(p in line for p in prefixes):
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                total += 1
                routed = r.get("routed", "")
                name = _nerve_name(routed, r.get("cmd", ""))
                if not name:
                    continue
                if routed == "subcommand":
                    subcmd[name] += 1
                elif routed == "script-auto":
                    script_auto[name] += 1
    except OSError:
        pass
    registered = _registered_nerves()
    used = set(subcmd)
    dead = sorted(registered - used)                          # registered but 0 calls this month
    return {
        "month": month, "total_records": total,
        "usage": subcmd.most_common(top),
        "attention_hot_scripts": script_auto.most_common(top),
        "attention_dead_nerves": dead,
        "registered_count": len(registered), "used_count": len(used & registered),
        "exit_dimension": "unavailable (ledger has no exit code; needs router exec→run change, Aster-gated)",
    }


def main() -> int:
    ap = argparse.ArgumentParser(prog="bh nerve-report")
    ap.add_argument("--month", default=time.strftime("%Y-%m"), help="YYYY-MM window (default: current month)")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = build(a.month, a.top)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0
    print(f"nerve-report {r['month']}: {r['total_records']} ledger records · "
          f"{r['used_count']}/{r['registered_count']} registered nerves used")
    print(f"\n[usage] top `bh <nerve>` calls (routed=subcommand):")
    for name, n in r["usage"]:
        print(f"  {n:7}  {name}")
    print(f"\n[attention·hot-scripts] frequent un-registered script-auto (register candidates?):")
    for name, n in r["attention_hot_scripts"][:10]:
        print(f"  {n:7}  {name}")
    print(f"\n[attention·dead-nerves] registered but 0 calls in {r['month']} ({len(r['attention_dead_nerves'])}):")
    for name in r["attention_dead_nerves"][:30]:
        print(f"  {name}")
    print(f"\n[exit dimension] {r['exit_dimension']}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)[:200]}, ensure_ascii=False))
        raise SystemExit(0)
