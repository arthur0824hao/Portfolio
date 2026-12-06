#!/usr/bin/env python3
"""wag-situation.py — aggregate situational surface for the WAG pulse (Arthur 2026-06-24「WAG 沒在正確時間
給我需要的資訊→BH 堆積腐敗」). The per-pulse prompt only gave inbox/WPT counts + the directed item, so the
PM never saw the BIG PICTURE (how many blocks, whose, how stale) and 60 WPTs rotted. This read-only tool
summarises the block board so the pulse can include it: blocks by owner, rot (stale-too-long) markers, and
PM-attention flags (done-but-still-blocked mislabels / blocked-on-Arthur). No writes; safe to call anywhere.

Usage: wag-situation.py [--for <agent>] [--json]
"""
import csv
import json
import os
import sys
import time

WORK = os.environ.get("WORK_ROOT", os.path.expanduser("~/Work"))
TSV = os.path.join(WORK, ".bh/sentinel-state/aster-active-plans.tsv")
# Roster SSoT (P-Finch-343): no hardcoded roster literal — read canonical agent-slots via bh_agents
# (also picks up wren now it's 主意識, 2026-06-25 topology sync; the old literal omitted wren).
sys.path.insert(0, os.path.join(WORK, ".bh/scripts/lib"))
try:
    from bh_agents import agent_names as _agent_names
except Exception:  # fallback roster
    _agent_names = lambda: ["aster", "wren", "finch", "lark", "corvus", "raven", "owl"]
SUBS = tuple(_agent_names())
STALE_DAYS = 3.0


def _ts_from_id(name: str):
    # ids often carry a date like 20260619 or 20260624T1717; pull a rough day for rot estimate
    import re
    m = re.search(r"20(\d{6})", name)
    if not m:
        return None
    s = m.group(1)
    try:
        return time.mktime(time.strptime("20" + s, "%Y%m%d"))
    except Exception:
        return None


def main() -> int:
    agent = None
    as_json = "--json" in sys.argv
    if "--for" in sys.argv:
        try:
            agent = sys.argv[sys.argv.index("--for") + 1].lower()
        except Exception:
            pass
    if not os.path.exists(TSV):
        print("(no plans tsv)"); return 0
    by_owner = {}
    pm_attention = {"done_but_blocked": [], "on_arthur": [], "stale": []}
    now = time.time()
    for r in csv.reader(open(TSV), delimiter="\t"):
        if len(r) < 11:
            continue
        status = r[6] if len(r) > 6 else ""
        owner = (r[7] if len(r) > 7 else "").lower()
        if owner not in SUBS:
            continue
        name, label = r[0], (r[2] + " " + (r[3] if len(r) > 3 else "")).lower()
        # Finch 2026-06-26: classify by the STATUS column (r[6]), NOT `"blocked" in r` list-membership —
        # a done/superseded row carrying the literal "blocked" in another field (e.g. a stale block/tag col)
        # was mis-counted as blocked → false 腐敗 flag (Lark FraudGTInductive…20260617: status=done yet
        # field[15]=="blocked"). Audit: 1 such FP, 0 misses (status==blocked ⊆ membership). mem30134.
        if status == "blocked":
            by_owner.setdefault(owner, {"blocked": 0, "active": 0})
            by_owner[owner]["blocked"] += 1
            # PM-attention heuristics (mislabels / where Arthur must act)
            # Finch 2026-06-24: only flag as "done-但-blocked(該關)" when the label says done AND carries
            # no remaining-work marker. UsageAuditProxy("build 完成,剩…接線") + IcdBfcacheStaleness
            # ("shipped(核心)…refetch-half BLOCKED") were false-flagged as 該關 — they're genuine partials,
            # not mislabels. A "核心 shipped, 另一半 pending" row must NOT read as closeable.
            _done_kw = ("done-superseded", "done+verified", "done+親view", "shipped(核心", "build 完成", "executed-loop")
            _remain_kw = ("剩", "pending", "blocked-", "refetch", "needs", "接線", "需", "另一半", "half ", "todo", "wip")
            # Finch 2026-06-25: PRECISE 卡-Arthur flag — the old loose "arthur"/"await" substring match
            # over-flagged 4 false-positive modes: (1) NOT-arthur-blocked / Arthur-granted-greenlit (mention
            # arthur but mean the opposite), (2) condition-gate/condition-wait (await a disk/GPU/runtime SIGNAL,
            # not Arthur), (3) incidental await/arthur in unrelated stage text, (4) genuine arthur-blocks whose
            # decision is ALREADY routed to await (e.g. "blocked-on-Arthur-await:finch-460"). Now flag ONLY when
            # an EXPLICIT blocked-on-arthur marker is present AND the decision is NOT already in the await surface.
            # Safe: genuine arthur-deadloops are also caught by the stuck-detector cron (P-Lark-97), not only this.
            _ll = label.lower()
            _arthur_blocked = ("blocked-on-arthur", "blocked on arthur", "needs-arthur", "needs arthur",
                               "arthur-decision-pending", "pending-arthur", "卡-arthur", "卡 arthur", "arthur must")
            _in_await = ("awaiting", "await:", "routed to await", "routed-to-await", "in await", "在 await",
                         "not-arthur-blocked", "not-arthur", "arthur-granted", "arthur-greenlit",
                         "arthur-explicit-defer", "arthur-answered", "arthur-ratif", "genuine-defer",
                         "condition-gate", "condition-wait")
            if any(k in label for k in _done_kw) and not any(k in label for k in _remain_kw):
                pm_attention["done_but_blocked"].append(f"{owner}:{name}")
            elif any(k in _ll for k in _arthur_blocked) and not any(k in _ll for k in _in_await):
                pm_attention["on_arthur"].append(f"{owner}:{name}")
            # Finch 2026-06-24 (Corvus process-tension flag): a multi-session focused build (data-eng +
            # ML reprogramming + ICL, e.g. Route C trainer) legitimately spans many pulses — advancing one
            # verified step per pulse is NOT rot. Exempt rows whose stage/label carries a multi-session
            # marker from the 腐敗 flag so the surface doesn't cry wolf on genuine long builds. Convention:
            # owner tags the stage with "multi-session" (or 多階/focused-build) to opt out.
            _multisession = any(k in label for k in ("multi-session", "multisession", "多階", "focused-build", "multi-pulse", "長工"))
            # Finch 2026-06-25: 腐敗(rot) ≠ legitimately-parked. A row blocked for an ARTICULATED, auto-resuming
            # reason (condition-wait / in-await / Arthur-explicit-defer / cadence-bound / deferred-backlog /
            # auto-resume) is correctly parked, NOT rotting — raw age>3d cried wolf on it every cruise pulse
            # (verified 2 pulses: StandingSweep auto-resume-on-verdict, AvatarStyleBuildout ICD-in-await,
            # Generative3D Arthur-Q2B-defer, HeadroomProxy proxy=B-deferred). Reuse the _in_await set + add
            # auto-resume/deferred-backlog/cadence markers. 腐敗 now fires ONLY on genuine rot: self-block /
            # bare "implement" stage with NO articulated auto-resume reason. Owner opts out by stating the
            # real blocker+resume condition in the stage (which they should do anyway).
            # blocked-on-<any roster peer> (or -review/-external/-infra/-diagnosis) = articulated dependency, not rot.
            # Finch 2026-06-25: generalized from hardcoded raven/aster to ANY roster agent (was missing
            # blocked-on-lark/corvus/owl → AvatarStyleBuildout blocked-on-lark-diagnosis false-flagged).
            # Finch 2026-06-26: generalized to ANY articulated `blocked-on-<token>` / `blocked on <token>`.
            # The curated roster+suffix list kept missing named-CONDITION blockers (Aster
            # blocked-on-mled-matrix-complete / ESUN wait-mled-s42 false-flagged 腐敗 every cruise). Design
            # intent: 腐敗 = stale block with NO stated reason; a row that NAMES what it waits on is articulated
            # = parked, not forgotten-rot. arthur-blocks still get the separate on_arthur flag (computed above),
            # and genuine deadloops are caught by the stuck-detector cron — so this only silences false rot-alarms.
            _blocked_on_dep = ("blocked-on-" in label or "blocked on " in label or
                               "-lane-in-progress" in label)
            # intentionally-parked backlog (roadmap-auto-planted to avoid WPT-storm) = not rot — consistent
            # with the wpt-staleness-sensor parked-backlog exemption (Finch 2026-06-26).
            _legit_parked = any(k in label for k in _in_await) or _blocked_on_dep or any(k in label for k in (
                "auto-resume", "auto-resumes", "deferred-backlog", "deferred backlog", "cadence-bound",
                "cadence bound", "resumes on", "resume-on", "resumes-on", "queued-focused", "non-finch-scope",
                "roadmap-backlog-auto-planted", "auto-planted-from-bundle", "not-active-sprint",
                "pull when prioritized", "pull-when-prioritized"))
            ts = _ts_from_id(name)
            if ts and (now - ts) > STALE_DAYS * 86400 and not _multisession and not _legit_parked:
                pm_attention["stale"].append(f"{owner}:{name} ({int((now-ts)/86400)}d)")
        elif status == "active":
            by_owner.setdefault(owner, {"blocked": 0, "active": 0})
            by_owner[owner]["active"] += 1

    out = {"by_owner": by_owner, "pm_attention": {k: v[:8] for k, v in pm_attention.items()},
           "totals": {"blocked": sum(o["blocked"] for o in by_owner.values()),
                      "active": sum(o["active"] for o in by_owner.values())}}
    if as_json:
        print(json.dumps(out, ensure_ascii=False)); return 0
    # human surface
    t = out["totals"]
    print(f"【WAG 大局】blocked={t['blocked']} active={t['active']} | " +
          " ".join(f"{o}(B{v['blocked']}/A{v['active']})" for o, v in sorted(by_owner.items())))
    pa = out["pm_attention"]
    if pa["done_but_blocked"]:
        print(f"  ⚠ done-但-blocked(該關): {len(pa['done_but_blocked'])} — " + ", ".join(pa["done_but_blocked"][:5]))
    if pa["stale"]:
        print(f"  ⚠ 腐敗(blocked>{int(STALE_DAYS)}d): {len(pa['stale'])} — " + ", ".join(pa["stale"][:5]))
    if pa["on_arthur"]:
        print(f"  ⚠ 卡-Arthur-可能沒進await: {len(pa['on_arthur'])} — " + ", ".join(pa["on_arthur"][:5]))
    if agent:
        mine = by_owner.get(agent, {"blocked": 0, "active": 0})
        print(f"  你({agent}): blocked={mine['blocked']} active={mine['active']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
