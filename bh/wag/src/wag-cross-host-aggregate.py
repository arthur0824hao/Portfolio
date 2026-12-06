#!/usr/bin/env python3
"""bh wag-cross-host-aggregate — generation-bound remote-edge aggregation for WAG seat truth
(Finch.BH.MinunAuthoritativeControlPlaneCutover.20260727 step8, Shrike P0
shrike-finch-seat-state-p0-20260728: node-c and node-x both PRIMARY, both running
wag-standalone-tick-loop.sh, each blindly overwriting the one shared
workbench-autonomic-governor.json with its own local-only tmux view -- confirmed live via
.bh/evidence/shrike/cross-host-seat-state-dual-writer-repro-20260728.md).

Root cause: wag.sh's tick writes `agents` for every seat in the signal roster, but a host can
only truthfully observe panes in its own local tmux -- a seat whose pane lives on the OTHER
host reports pane_missing=true there. Both hosts write the SAME shared path
(sentinel-state/workbench-autonomic-governor.json) with `>` (full overwrite), so whichever
host's tick runs last wins for EVERY seat, including ones it cannot see -- alternating
correct/false-idle every tick.

Fix shape (Shrike's own disposition in the repro evidence): do not stop either writer until
the remaining truth can consume remote edge state. So each host keeps ticking and writes its
own per-host snapshot instead of the shared file directly; this aggregator (idempotent, safe
to run from either host, safe to run concurrently) merges every known per-host snapshot into
the canonical file. Per seat, prefer a FRESH snapshot that can actually see the pane
(pane_missing=false) over one that cannot; prefer the seat's declared agent-slots.yaml
runtime_host on a tie; a seat with no fresh non-stale visibility from ANY host is reported
edge_status=remote-dead (distinct from a genuine local idle/missing pane) rather than silently
becoming a false idle. This makes the shared truth commutative across writer interleaving --
correct regardless of which host's tick happens to run last -- without requiring a single
writer PROCESS.

Usage: bh wag-cross-host-aggregate [--json] [--stale-sec N] [--dry-run]
  --dry-run   compute and print the merge; do not write the canonical file (diagnostics only)
Always exit 0 (an aggregation pass is informational plumbing, not a gate); write failures are
reported in the output but never raise.
"""
from __future__ import annotations
import argparse, json, os, sys, time

WORK_ROOT = os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))
STATE_DIR = os.path.join(WORK_ROOT, ".bh/sentinel-state")
EDGE_DIR = os.path.join(STATE_DIR, "wag-host-edge")
CANONICAL_PATH = os.path.join(STATE_DIR, "workbench-autonomic-governor.json")
DIAGNOSTIC_PATH = os.path.join(STATE_DIR, "workbench-autonomic-governor.cross-host.json")
SLOTS_PATH = os.path.join(WORK_ROOT, ".bh/config/agent-slots.yaml")

DEFAULT_STALE_SEC = 150  # 2.5x the 60s default tick interval: tolerate one missed tick, not two


def _load_runtime_hosts():
    """agent -> declared runtime_host, parsed without a hard PyYAML dependency (mirrors the
    lightweight parse style already used by bh-nerve-ledger-promotion-prep.py's _registered_names()
    for the same reason: this script must not hard-fail if pyyaml is ever absent from a host)."""
    hosts = {}
    if not os.path.exists(SLOTS_PATH):
        return hosts
    try:
        import yaml
        with open(SLOTS_PATH, encoding="utf-8") as fh:
            d = yaml.safe_load(fh) or {}
        for cfg in (d.get("slots") or {}).values():
            agent = cfg.get("current")
            host = cfg.get("runtime_host")
            if agent and host:
                hosts[agent] = host
        return hosts
    except Exception:
        pass
    # fallback: line-based scan (current:/runtime_host: alternate within each slot block)
    agent = None
    for line in open(SLOTS_PATH, encoding="utf-8", errors="replace"):
        s = line.strip()
        if s.startswith("current:"):
            agent = s.split(":", 1)[1].strip()
        elif s.startswith("runtime_host:") and agent:
            hosts[agent] = s.split(":", 1)[1].strip()
            agent = None
    return hosts


def _load_edge_snapshots():
    """Read every per-host snapshot under wag-host-edge/. Each file's own basename is NOT
    trusted as the host identity (a stale filename could outlive a rename); the `host` field
    inside the JSON body is authoritative, matching the write side in wag.sh."""
    snaps = []
    if not os.path.isdir(EDGE_DIR):
        return snaps
    for name in sorted(os.listdir(EDGE_DIR)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(EDGE_DIR, name)
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except Exception as e:
            snaps.append({"host": None, "file": name, "load_error": str(e), "agents": {}})
            continue
        d["file"] = name
        snaps.append(d)
    return snaps


def aggregate(stale_sec: int = DEFAULT_STALE_SEC, now_epoch: float | None = None):
    now_epoch = time.time() if now_epoch is None else now_epoch
    runtime_hosts = _load_runtime_hosts()
    snaps = _load_edge_snapshots()

    for s in snaps:
        gen = s.get("generated_at_epoch")
        s["_stale"] = (gen is None) or ((now_epoch - float(gen)) > stale_sec) or ("load_error" in s)

    seat_names = set(runtime_hosts.keys())
    for s in snaps:
        seat_names |= set((s.get("agents") or {}).keys())

    merged_agents = {}
    audit = {}
    for seat in sorted(seat_names):
        candidates = []
        for s in snaps:
            data = (s.get("agents") or {}).get(seat)
            if data is None:
                continue
            candidates.append({
                "host": s.get("host") or "<unknown>",
                "file": s.get("file"),
                "stale": bool(s.get("_stale")),
                "generated_at_epoch": s.get("generated_at_epoch"),
                "pane_missing": bool(data.get("pane_missing", True)),
                "data": data,
            })
        declared_host = runtime_hosts.get(seat)
        audit[seat] = {"declared_runtime_host": declared_host, "candidates": [
            {k: v for k, v in c.items() if k != "data"} for c in candidates
        ]}

        fresh_visible = [c for c in candidates if not c["stale"] and not c["pane_missing"]]
        if fresh_visible:
            def _rank(c):
                on_declared_host = 1 if (declared_host and c["host"] == declared_host) else 0
                gen = c["generated_at_epoch"] or 0
                return (on_declared_host, gen)
            winner = max(fresh_visible, key=_rank)
            edge_status = "ok" if (not declared_host or winner["host"] == declared_host) else "wrong-host"
            out = dict(winner["data"])
            out["edge_status"] = edge_status
            out["edge_host"] = winner["host"]
            merged_agents[seat] = out
            audit[seat]["winner"] = {"host": winner["host"], "edge_status": edge_status}
            continue

        fresh_missing = [c for c in candidates if not c["stale"] and c["pane_missing"]]
        if fresh_missing:
            def _rank(c):
                on_declared_host = 1 if (declared_host and c["host"] == declared_host) else 0
                gen = c["generated_at_epoch"] or 0
                return (on_declared_host, gen)
            winner = max(fresh_missing, key=_rank)
            out = dict(winner["data"])
            out["edge_status"] = "ok"  # genuinely observed missing by a live, fresh host -- not a truth gap
            out["edge_host"] = winner["host"]
            merged_agents[seat] = out
            audit[seat]["winner"] = {"host": winner["host"], "edge_status": "ok"}
            continue

        # no fresh candidate at all (every mention of this seat is stale, or nobody mentions it):
        # remote-dead, distinct from a genuine locally-observed idle/missing pane.
        stale_any = [c for c in candidates if c["stale"]]
        basis = max(stale_any, key=lambda c: c["generated_at_epoch"] or 0) if stale_any else None
        out = dict(basis["data"]) if basis else {
            "active_wpt": 0, "inbox_items": 0, "inbox_signal": False, "workset": "",
            "pane": "", "idle": True, "pane_missing": True, "actionable": False,
            "cadence": 0, "wake_mode": "unknown", "elapsed": 0, "wake_sent": False,
            "delivery": "no-edge-data", "state": "unknown",
        }
        out["idle"] = True
        out["pane_missing"] = True
        out["edge_status"] = "remote-dead"
        out["edge_host"] = declared_host or (basis["host"] if basis else None)
        merged_agents[seat] = out
        audit[seat]["winner"] = {"host": out["edge_host"], "edge_status": "remote-dead"}

    return merged_agents, audit, snaps


def main(argv):
    ap = argparse.ArgumentParser(prog="bh wag-cross-host-aggregate")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-sec", type=int, default=DEFAULT_STALE_SEC)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    merged_agents, audit, snaps = aggregate(stale_sec=a.stale_sec)

    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    canonical_prev = {}
    if os.path.exists(CANONICAL_PATH):
        try:
            canonical_prev = json.load(open(CANONICAL_PATH, encoding="utf-8"))
        except Exception:
            canonical_prev = {}
    canonical = dict(canonical_prev)
    canonical["ok"] = True
    canonical["mode"] = "cross-host-aggregated"
    canonical["generated_at"] = ts
    canonical["agents"] = merged_agents

    written = False
    write_error = None
    if not a.dry_run:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = CANONICAL_PATH + f".tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(canonical, fh, ensure_ascii=False)
            os.replace(tmp, CANONICAL_PATH)
            with open(DIAGNOSTIC_PATH, "w", encoding="utf-8") as fh:
                json.dump({"generated_at": ts, "snapshots_considered": len(snaps), "audit": audit}, fh, ensure_ascii=False, indent=2)
            written = True
        except Exception as e:
            write_error = str(e)

    remote_dead = [s for s, d in merged_agents.items() if d.get("edge_status") == "remote-dead"]
    wrong_host = [s for s, d in merged_agents.items() if d.get("edge_status") == "wrong-host"]

    result = {
        "ok": write_error is None, "written": written, "write_error": write_error,
        "snapshots_considered": len(snaps),
        "hosts_seen": sorted({s.get("host") for s in snaps if s.get("host")}),
        "seats": len(merged_agents), "remote_dead": remote_dead, "wrong_host": wrong_host,
        "canonical_path": CANONICAL_PATH, "diagnostic_path": DIAGNOSTIC_PATH,
    }
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"aggregated {result['seats']} seats from {result['snapshots_considered']} host snapshot(s) "
              f"(hosts_seen={result['hosts_seen']})")
        if remote_dead:
            print(f"  remote-dead: {remote_dead}")
        if wrong_host:
            print(f"  wrong-host: {wrong_host}")
        print(f"  written={written} canonical={CANONICAL_PATH}" + (f" ERROR={write_error}" if write_error else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
