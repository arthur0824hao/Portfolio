#!/usr/bin/env python3
"""wag-tier-baseline-daily.py — daily WAG priority-tier baseline summary.

P-Finch-157 Q1 必要修改 (Arthur 2026-05-31): 在 24h baseline 期內每日自動 summarise
WAG tier 分布 + fire/suppress 比例, 讓 Arthur 24h 後看 summary 決定是否 flip
WAG_TIER_DRYRUN 0 (Phase-2A enforcement)。

讀 .bh/sentinel-log/wag/events-<date>.jsonl (每筆 = 一次 WAG tick 的 tier classify
decision), 聚合成:
  - tier 分布 (P0/P1/P3/suppress)
  - delivery 結果 (pane=實際 fire / suppress / working-deferred / 其他)
  - per-agent 細分
  - dryrun 模式 (1=classify-only, 0=enforcing)
  - fire/suppress 比例 (fire = delivery 'pane'; suppress = tier 'suppress' 或 delivery 'suppress')
寫 .bh/sentinel-state/wag-tier-baseline/<date>.json (canonical date-based; day-N 由 baseline
起始日推導, date 命名較 robust — 與 Arthur 'day-{N}' 等價, N 可後算)。

Usage:
  wag-tier-baseline-daily.py [--date YYYY-MM-DD] [--json]
  (no args = 今天; cron BH.cron.wag-tier-baseline-daily 每日跑)
"""
from __future__ import annotations
import argparse
import collections
import json
import os
from datetime import datetime, timezone
from pathlib import Path


def work_root() -> Path:
    env = os.environ.get("WORK_ROOT")
    if env:
        return Path(env)
    # script at .bh/scripts/wag/ → 3 levels up
    return Path(__file__).resolve().parents[3]


def summarise(events_path: Path) -> dict:
    tier = collections.Counter()
    delivery = collections.Counter()
    dryrun = collections.Counter()
    per_agent: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    total = 0
    fired = 0          # delivery == 'pane' (實際喚醒送達)
    suppressed = 0     # tier == 'suppress' OR delivery startswith 'suppress'
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            total += 1
            t = str(d.get("tier") or "unknown")
            dlv = str(d.get("delivery") or "none")
            tier[t] += 1
            delivery[dlv[:24]] += 1
            dryrun[str(d.get("dryrun"))] += 1
            agent = str(d.get("agent") or "unknown").lower()
            per_agent[agent][t] += 1
            if dlv == "pane":
                fired += 1
            if t == "suppress" or dlv.startswith("suppress"):
                suppressed += 1
    ratio = round(fired / suppressed, 4) if suppressed else (None if fired == 0 else float("inf"))
    balance = tier_balance_score(tier, total)
    return {
        "total_events": total,
        "tier_distribution": dict(tier),
        "delivery_distribution": dict(delivery.most_common()),
        "dryrun_mode": dict(dryrun),
        "fired_count": fired,
        "suppressed_count": suppressed,
        "fire_suppress_ratio": ratio,
        "tier_balance_score": balance["score"],
        "tier_balance_health": balance["health"],
        "tier_balance_notes": balance["notes"],
        "per_agent_tier": {a: dict(c) for a, c in sorted(per_agent.items())},
    }


def tier_balance_score(tier: collections.Counter, total: int) -> dict:
    """P-Finch-157 gap-6: 0..1 health score for WAG tier distribution (Workbench WAG-health surface).
    Penalises two unhealthy regimes: (a) suppress-dominated (>70% → WAG suppressing nearly everything,
    low signal) and (b) P0-flooded (>15% urgent → alarm fatigue). 1.0 = balanced. Heuristic, not a gate."""
    if total <= 0:
        return {"score": None, "health": "no-data", "notes": ["no events"]}
    p0 = tier.get("P0", 0) / total
    supp = tier.get("suppress", 0) / total
    score = 1.0
    notes = []
    if supp > 0.70:
        pen = min(0.5, (supp - 0.70))
        score -= pen
        notes.append(f"suppress-dominated {supp:.0%} (>70%) -{pen:.2f}")
    if p0 > 0.15:
        pen = min(0.5, (p0 - 0.15) * 2)
        score -= pen
        notes.append(f"P0-flooded {p0:.0%} (>15% alarm-fatigue risk) -{pen:.2f}")
    score = max(0.0, round(score, 3))
    health = "healthy" if score >= 0.8 else "degraded" if score >= 0.5 else "unhealthy"
    if not notes:
        notes.append(f"balanced (P0={p0:.0%} suppress={supp:.0%})")
    return {"score": score, "health": health, "notes": notes}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: today UTC)")
    ap.add_argument("--json", action="store_true", help="print summary JSON to stdout")
    args = ap.parse_args()

    root = work_root()
    date = args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    events_path = root / ".bh" / "sentinel-log" / "wag" / f"events-{date}.jsonl"
    out_dir = root / ".bh" / "sentinel-state" / "wag-tier-baseline"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{date}.json"

    summary = summarise(events_path)
    summary["date"] = date
    summary["events_file"] = str(events_path.relative_to(root)) if events_path.exists() else None
    summary["events_file_present"] = events_path.exists()
    summary["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary["note"] = ("dryrun=1 全程 = WAG tier classify-only 未 enforce; Phase-2A flip dryrun=0 "
                       "前 Arthur 看 24h baseline 決定。fire=delivery 'pane'; suppress=tier 'suppress' 或 delivery 'suppress'。")

    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"wag-tier-baseline: {date} → {out_path.relative_to(root)} "
              f"(events={summary['total_events']} fired={summary['fired_count']} "
              f"suppressed={summary['suppressed_count']} ratio={summary['fire_suppress_ratio']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
