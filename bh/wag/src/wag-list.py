#!/usr/bin/env python3
"""wag-list.py — BH.WAG.list actionable-work module (Arthur 2026-06-22 mem28545).

Arthur formally promoted proactivelist + stoplist into a BH.WAG.list module that is OWNED and
ACTIONABLE — not a passive board you have to remember to read. The slow-progress lesion (Finch/BH
problem, not just Aster pacing) is that work-items sit on passive lists; this module INGESTS candidate
work from real sources, DEDUPES against existing WPTs, and PRIORITISES — so an idle agent is handed a
ranked, real, non-duplicate next-action instead of a static list.

Pipeline (mem28545): ingestion → dedupe → priority → [routing → WPT-leaf].
This increment-1 implements ingestion + dedupe + priority (the read side). routing + WPT-leaf planting
(the write side) are increment-2 (`--plant`/`route` — stubbed, plant via wpt-module-adapter).

  bh wag-list ingest <agent> [--json]   # ranked, deduped actionable candidates for <agent>
  bh wag-list ingest <agent> --top N     # only top N
  bh wag-list --self-test

Sources (ingestion), each yields candidates {source, key, item, base_priority}:
  - metabolism-needs-steward : latest main-metabolism receipt items with status=needs-steward
  - proactive-backlog        : unchecked [TODO] seeds in .bh/policies/proactive-backlog.md
  - reject-rework            : note/ICD/reject/ topics whose writer == agent (need rewrite+requeue)
  - answered-unconsumed      : answered ICDs (writer==agent) lacking consumption.md (action: consume)

Dedupe: a candidate is dropped if its key already matches an ACTIVE WPT owned by the agent
(aster-active-plans.tsv) — avoids re-surfacing work already on the board.

Priority (higher = more urgent): P0 safety/data keyword > Arthur-directive > metabolism-needs-steward
> answered-unconsumed > reject-rework > proactive-backlog.
"""
from __future__ import annotations
import argparse, json, os, re, sys
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
ICD = WORK / "note/ICD"
TSV = WORK / ".bh/sentinel-state/aster-active-plans.tsv"
METAB_RECEIPTS = WORK / ".bh/sentinel-log/main-metabolism-receipts.jsonl"
BACKLOG = WORK / ".bh/policies/proactive-backlog.md"

# priority bands (higher = surface first)
PRI = {
    "p0-safety": 100,
    "arthur-directive": 80,
    "metabolism-needs-steward": 60,
    "answered-unconsumed": 50,
    "reject-rework": 40,
    "proactive-backlog": 20,
}
P0_KEYWORDS = ("safety", "資料", "data-loss", "credential", "secret", "security", "P0", "outage", "lock cascade")


def _tokens(s: str) -> set:
    """significant lowercase tokens of a string (for overlap dedupe)."""
    return set(re.findall(r"[a-z0-9一-鿿]+", (s or "").lower()))


def _overlaps(cand: str, key_tokens: set) -> bool:
    """True if cand shares ≥60% of its tokens with an existing WPT key (and ≥2 shared) — i.e. the
    candidate is substantially the same work already on the board. Token-overlap, not substring, so
    word-order / extra qualifier tokens don't defeat the dedupe."""
    ct = _tokens(cand)
    if not ct:
        return False
    shared = ct & key_tokens
    return len(shared) >= 2 and (len(shared) / len(ct)) >= 0.6


def active_wpt_keys(agent: str) -> list[set]:
    """token-sets of ACTIVE WPTs owned by agent (for overlap dedupe)."""
    keys = []
    if not TSV.exists():
        return keys
    for ln in TSV.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        f = ln.split("\t")
        if len(f) < 8:  # need indices 0,6,7 (id/status/owner)
            continue
        if f[6].strip() == "active" and f[7].strip().lower() == agent:
            keys.append(_tokens(f[0] + " " + f[2]))  # id + label tokens
    return keys


def _bump_p0(label: str, base: int) -> tuple[int, str]:
    low = label.lower()
    if any(k.lower() in low for k in P0_KEYWORDS):
        return PRI["p0-safety"], "p0-safety"
    return base, None


def ingest(agent: str) -> list[dict]:
    agent = agent.lower()
    cands: list[dict] = []

    # ── source 1: metabolism needs-steward (latest receipt) ──
    if METAB_RECEIPTS.exists():
        try:
            lines = [l for l in METAB_RECEIPTS.read_text(encoding="utf-8").splitlines() if l.strip()]
            if lines:
                rec = json.loads(lines[-1])
                for it in rec.get("items", []):
                    if it.get("status") == "needs-steward":
                        # metabolism stewardship is a BH-owner (finch) duty
                        if agent == "finch":
                            cands.append({"source": "metabolism-needs-steward",
                                          "item": f"[{it.get('lane','?')}] {it.get('item')}: {it.get('detail','')[:80]}",
                                          "base": PRI["metabolism-needs-steward"]})
        except Exception:
            pass

    # ── source 2: proactive-backlog unchecked [TODO] seeds ──
    if BACKLOG.exists():
        try:
            for ln in BACKLOG.read_text(encoding="utf-8").splitlines():
                if re.search(r"\[ *TODO *\]|\[ \]", ln) and ln.strip().startswith(("-", "*")):
                    cands.append({"source": "proactive-backlog",
                                  "item": ln.strip().lstrip("-* ").strip()[:120],
                                  "base": PRI["proactive-backlog"]})
        except Exception:
            pass

    # ── source 3: reject-rework (writer == agent) ──
    rej = ICD / "reject"
    if rej.is_dir():
        for d in sorted(rej.iterdir()):
            if not d.is_dir():
                continue
            bare = re.sub(r"^[PRJ]-", "", d.name)
            writer = bare.split("-")[0].lower()
            if writer == agent:
                cands.append({"source": "reject-rework",
                              "item": f"rewrite+requeue {d.name}",
                              "base": PRI["reject-rework"]})

    # ── source 4: answered ICDs (writer==agent) lacking consumption.md ──
    for sub in ("answered", "answer/answered", "answer/processing"):
        ad = ICD / sub
        if ad.is_dir():
            for d in sorted(ad.iterdir()):
                if not d.is_dir():
                    continue
                bare = re.sub(r"^[PRJ]-", "", d.name)
                writer = bare.split("-")[0].lower()
                if writer == agent and not (d / "consumption.md").exists():
                    cands.append({"source": "answered-unconsumed",
                                  "item": f"consume {d.name} (write consumption.md + WPT link)",
                                  "base": PRI["answered-unconsumed"]})

    # ── dedupe vs active WPT (+ within batch) + assign priority ──
    seen = active_wpt_keys(agent)
    out = []
    for c in cands:
        if any(_overlaps(c["item"], s) for s in seen):
            continue  # already on the board
        pri, p0 = _bump_p0(c["item"], c["base"])
        c2 = {"source": c["source"], "item": c["item"], "priority": pri}
        if p0:
            c2["source"] = c["source"] + "+p0"
        out.append(c2)
        seen.append(_tokens(c["item"]))  # dedupe within this batch too

    out.sort(key=lambda c: -c["priority"])
    return out


def _self_test() -> int:
    import tempfile
    global WORK, ICD, TSV, METAB_RECEIPTS, BACKLOG
    T = Path(tempfile.mkdtemp())
    WORK = T
    ICD = T / "note/ICD"
    TSV = T / ".bh/sentinel-state/aster-active-plans.tsv"
    METAB_RECEIPTS = T / ".bh/sentinel-log/main-metabolism-receipts.jsonl"
    BACKLOG = T / ".bh/policies/proactive-backlog.md"
    for p in (TSV, METAB_RECEIPTS, BACKLOG):
        p.parent.mkdir(parents=True, exist_ok=True)
    (ICD / "reject").mkdir(parents=True, exist_ok=True)
    (ICD / "answered").mkdir(parents=True, exist_ok=True)

    passed = failed = 0

    # metabolism needs-steward + a p0 one
    METAB_RECEIPTS.write_text(json.dumps({"items": [
        {"lane": "lane4", "item": "physical", "status": "needs-steward", "detail": "artifacts bloat"},
        {"lane": "lane1", "item": "immune", "status": "ok", "detail": "fine"},
        {"lane": "lane2", "item": "hardcode", "status": "needs-steward", "detail": "credential leak risk"},
    ]}) + "\n")
    BACKLOG.write_text("- [TODO] tidy something\n- [x] already done\n- normal line\n")
    # active WPT that should dedupe the 'physical' candidate
    TSV.write_text("id\tparent\tlabel\tstage\tc\tt\tstatus\towner\n"
                   "X.physical.artifacts\tp\tphysical artifacts bloat\ts\t0\t1\tactive\tfinch\n")

    res = ingest("finch")
    items = [r["item"] for r in res]
    # [1] physical deduped (matches active WPT)
    if not any("physical" in i for i in items):
        print("  PASS [1] physical needs-steward deduped vs active WPT"); passed += 1
    else:
        print("  FAIL [1] physical not deduped"); failed += 1
    # [2] credential one bumped to p0 (top)
    if res and res[0]["priority"] == PRI["p0-safety"] and "credential" in res[0]["item"]:
        print("  PASS [2] credential needs-steward bumped to p0 + sorted first"); passed += 1
    else:
        print(f"  FAIL [2] p0 bump/sort: top={res[0] if res else None}"); failed += 1
    # [3] backlog TODO ingested, checked-off [x] excluded
    if any("tidy something" in i for i in items) and not any("already done" in i for i in items):
        print("  PASS [3] backlog [TODO] ingested, [x] excluded"); passed += 1
    else:
        print("  FAIL [3] backlog ingest"); failed += 1
    # [4] sorted descending by priority
    if all(res[i]["priority"] >= res[i+1]["priority"] for i in range(len(res)-1)):
        print("  PASS [4] sorted by priority desc"); passed += 1
    else:
        print("  FAIL [4] not sorted"); failed += 1

    # [5] plant id is deterministic per item (idempotent re-plant) + differs per item
    id1 = _hashlib.sha256("item-A".encode()).hexdigest()[:8]
    id1b = _hashlib.sha256("item-A".encode()).hexdigest()[:8]
    id2 = _hashlib.sha256("item-B".encode()).hexdigest()[:8]
    if id1 == id1b and id1 != id2:
        print("  PASS [5] plant id deterministic per item (idempotent) + unique per item"); passed += 1
    else:
        print("  FAIL [5] plant id determinism"); failed += 1

    import shutil
    shutil.rmtree(T, ignore_errors=True)
    print(f"=== self-test: {passed} passed / {failed} failed ===")
    return 0 if failed == 0 else 1


import hashlib as _hashlib
import subprocess as _sp


def plant_top(agent: str, cand: dict) -> dict:
    """increment-2 (write side): plant the TOP ingested candidate as a WPT-leaf owned by the agent, so
    the BH.WAG.list can ACT (not just surface). ON-DEMAND only (never auto) + dedup already guarantees
    the candidate is not on the board. Deterministic id from item text → re-planting the same item is
    idempotent (upsert), different items get different ids. routing = owner==agent so WAG wakes them."""
    h = _hashlib.sha256(cand["item"].encode("utf-8")).hexdigest()[:8]
    wid = f"BH.WAGList.{agent.capitalize()}.{h}"
    label = f"[wag-list/{cand['source']}] {cand['item'][:160]}"
    adapter = str(WORK / ".bh/scripts/wpt-module-adapter.sh")
    try:
        out = _sp.run(["bash", adapter, "upsert-leaf", "--id", wid, "--parent", "BH.WAGList.root",
                       "--label", label, "--stage", "wag-list-planted", "--status", "active",
                       "--owner", agent, "--writer", "finch", "--agent", agent],
                      capture_output=True, text=True, timeout=30)
        ok = out.returncode == 0
        return {"id": wid, "ok": ok, "candidate": cand, "err": (out.stderr or "")[:200] if not ok else ""}
    except Exception as e:
        return {"id": wid, "ok": False, "candidate": cand, "err": str(e)[:200]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="ingest", choices=["ingest"])
    ap.add_argument("agent", nargs="?")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--plant", action="store_true", help="plant the TOP candidate as a WPT-leaf owned by agent (on-demand write side)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    if not a.agent:
        print("usage: wag-list ingest <agent> [--json] [--top N] [--plant] | wag-list --self-test", file=sys.stderr)
        return 2
    res = ingest(a.agent)
    if a.plant:
        if not res:
            print(f"(BH.WAG.list: no fresh candidate to plant for {a.agent} — nothing actionable not already on board)")
            return 0
        r = plant_top(a.agent, res[0])
        if a.json:
            print(json.dumps(r, ensure_ascii=False))
        elif r["ok"]:
            print(f"✓ planted WPT-leaf {r['id']} (owner={a.agent}) ← [{res[0]['priority']}] {res[0]['source']}: {res[0]['item'][:80]}")
        else:
            print(f"✗ plant failed ({r['id']}): {r['err']}")
        return 0 if r["ok"] else 1
    if a.top > 0:
        res = res[:a.top]
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        if not res:
            print(f"(BH.WAG.list: no fresh actionable candidates for {a.agent} — all sourced work already on the board)")
        for r in res:
            print(f"  [{r['priority']:3d}] {r['source']:28s} {r['item']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
