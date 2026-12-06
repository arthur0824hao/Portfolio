#!/usr/bin/env python3
"""ep-pod-pin-discipline-lint — BH-side read-only lint for EP pod/pin constitution discipline.

Lark spec 2026-07-09 (Woodpecker constitution clause_6/clause_7; ep harness handoff, same pattern as
ep-progress-freshness-lint mem34518). Two clauses:

  clause_7 — a non-emergency experiment row carrying a NON-EMPTY preferred_worker is a bare pin of the
    escape nerve (preferred_worker is meant to be an escape nerve; normal path = EP picks the worker).
    Sanctioned/emergency-audited pins are EXEMPT — identified by a provenance marker in extra (jsonb):
      1. extra ? 'preferred_worker_manual_set'   (ep experiment set-preferred-worker; has reason/actor)
      2. extra ? 'preferred_worker_selfheal'      (selfheal reconciler transient pin — MUST exempt)
      3. auto-opened-paid signature: preferred_worker LIKE 'runpod-%' AND extra->>'allow_local_fallback'='false'
    Violation = preferred_worker non-empty AND none of the 3 → flag/antigen. Mechanism: a bare pin of an
    offline pod → WAITING_GRACE catch-22.
    ★Scope: DEFAULT flags only NON-TERMINAL experiments (a live/pending bare pin is the actionable harm;
    terminal COMPLETED/NEEDS_RERUN historical pins are archaeology). --all sweeps every status.

  clause_6 — PAYLOAD_SYNCED_TO_S3 proof must precede provider-ensure (opening a paid pod). This is a
    RUNTIME sync-state gate (proof = sync_state=='PAYLOAD_SYNCED_TO_S3_NETDISK', canonical reader
    ep/cli/ep.py::_runpod_latest_sync_state + gate _runpod_s3_netdisk_proof_ok), NOT a registry column.
    A clean BH-side lint needs a read-only EP surface for per-exp sync_state — Lark is adding
    `ep runpod sync-state <name> --json`. Until then this lint reports clause_6 as PENDING (no blind
    EP-internal parsing — EP-autonomy iron rule mem26747).

Read-ONLY on exp_registry.experiments (never edits EP). Owner: Finch (BH lint). Lark owns the EP-side
resolver/CLI. Default WARN; --strict → exit 1.

Usage: bh ep-pod-pin-discipline-lint [--all] [--status S] [--json] [--strict]
"""
import sys
import json

TERMINAL_STATUSES = ("COMPLETED", "NEEDS_RERUN", "FAILED", "CANCELLED", "ARCHIVED", "SUPERSEDED")


def _pg():
    import os
    import psycopg2
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
    from workmem_pg import connect_kwargs  # EP is the node-c singleton: <IP>:5432 (mem68464)
    return psycopg2.connect(**connect_kwargs("ExperimentPipeline-database", connect_timeout=5))


def clause7(scope_all: bool, status_filter):
    """Return bare-pin violations. Read-only. Exempts the 3 sanctioned provenance markers."""
    conn = _pg()
    cur = conn.cursor()
    cur.execute("SET search_path=exp_registry,public")
    where = [
        "preferred_worker IS NOT NULL", "preferred_worker <> ''",
        "NOT (extra ? 'preferred_worker_manual_set')",
        "NOT (extra ? 'preferred_worker_selfheal')",
        "NOT (preferred_worker LIKE 'runpod-%%' AND extra->>'allow_local_fallback' = 'false')",
    ]
    params = []
    if status_filter:
        where.append("status::text = %s")
        params.append(status_filter)
    elif not scope_all:
        where.append("status::text <> ALL(%s)")
        params.append(list(TERMINAL_STATUSES))
    cur.execute(f"SELECT name, status, preferred_worker FROM experiments WHERE {' AND '.join(where)} "
                f"ORDER BY status, name", params)
    rows = [{"name": r[0], "status": r[1], "preferred_worker": r[2]} for r in cur.fetchall()]
    conn.close()
    return rows


def clause6():
    """clause_6 = PAYLOAD_SYNCED_TO_S3 proof must precede provider-ensure (open a paid pod). Wired to
    Lark's read-only `ep runpod sync-state --json` (commit 9ca0651): the SAME reader the paid-pod
    preflight gate uses (_runpod_latest_sync_state / _runpod_s3_netdisk_proof_ok), so what this lint sees
    == what the gate sees. Proof = s3_netdisk_proof_ok (sync_state==PAYLOAD_SYNCED_TO_S3_NETDISK).
    sync_state is per-run/order (events.jsonl), NOT per-experiment (a run may span experiment_names).
    We surface runs LACKING S3-netdisk proof — a run that opened (or would open) a paid pod without it
    is the clause_6 harm; the ordering itself is enforced by the gate, this lint audits the proof state."""
    import subprocess
    try:
        p = subprocess.run(["bh", "ep", "runpod", "sync-state", "--json"],
                           capture_output=True, text=True, timeout=40)
        data = json.loads(p.stdout)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": str(exc),
                "note": "clause_6 reader `ep runpod sync-state --json` not callable (Lark EP-side)."}
    runs = data.get("runs", [])
    # ★Precise violation (Lark 2026-07-09): clause_6 only bites the ORDER (paid-pod) path. A local-only
    # `source==run` legitimately has no S3 proof (not paid → not required); a DRY_RUN_SYNC_PREVIEW never
    # opens a paid pod. Flagging every no-proof run is a cry-wolf false-positive storm (my first cut did:
    # 8 flags = 7 local + 1 dry-run, all FP). True violation = paid-order path, no S3 proof, not preview.
    viol = [{"run_id": r.get("run_id"), "sync_state": r.get("sync_state"),
             "any_sync_ok": r.get("any_sync_ok")}
            for r in runs
            if r.get("source") == "order" and not r.get("s3_netdisk_proof_ok")
            and not r.get("is_dry_run_preview")]
    return {"available": True, "total_runs": len(runs),
            "order_runs": sum(1 for r in runs if r.get("source") == "order"),
            "no_s3_proof": viol, "no_s3_proof_count": len(viol)}


def main(argv):
    if "-h" in argv or "--help" in argv:
        print("Usage: bh ep-pod-pin-discipline-lint [--all] [--status S] [--json] [--strict]")
        return 0
    scope_all = "--all" in argv
    strict = "--strict" in argv
    as_json = "--json" in argv
    status_filter = None
    if "--status" in argv:
        i = argv.index("--status")
        if i + 1 < len(argv):
            status_filter = argv[i + 1]

    try:
        v7 = clause7(scope_all, status_filter)
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "error": str(exc)}
        print(json.dumps(out) if as_json else f"ep-pod-pin-discipline-lint: {exc}")
        return 0
    c6 = clause6()

    if as_json:
        print(json.dumps({"ok": True, "clause7_violations": v7, "clause7_count": len(v7),
                          "scope": ("all" if scope_all else (status_filter or "non-terminal")),
                          "clause6": c6, "strict": strict}, ensure_ascii=False, indent=2))
    else:
        scope = "all statuses" if scope_all else (status_filter or "non-terminal (live/pending)")
        print(f"== clause_7: non-emergency bare preferred_worker pins ({scope}) ==")
        if not v7:
            print("  clean — no bare-pin violations in scope")
        for r in v7:
            print(f"  {'FAIL' if strict else 'WARN'} {r['name']}  status={r['status']}  "
                  f"preferred_worker={r['preferred_worker']} (no sanctioned marker → bare escape-nerve pin)")
        print("\n== clause_6: paid-order runs lacking S3-netdisk proof (source=order, not dry-run) ==")
        if not c6.get("available"):
            print(f"  reader unavailable: {c6.get('note') or c6.get('error')}")
        elif not c6.get("no_s3_proof"):
            print(f"  clean — {c6.get('order_runs', 0)} paid-order run(s) all have S3-netdisk proof "
                  f"(local `source=run` runs legitimately exempt; {c6.get('total_runs', 0)} total)")
        else:
            for r in c6["no_s3_proof"]:
                print(f"  {'FAIL' if strict else 'WARN'} run={r['run_id']}  sync_state={r['sync_state']} "
                      f"(paid-order path, no s3_netdisk_proof → clause_6 violation; any_sync_ok={r['any_sync_ok']})")
            print(f"  ({c6['no_s3_proof_count']}/{c6.get('order_runs', 0)} paid-order runs lack S3 proof)")
        c6_bad = c6.get("no_s3_proof_count", 0) if c6.get("available") else 0
        print(f"\n{len(v7)} clause_7 + {c6_bad} clause_6 finding(s) "
              f"({'FAIL-closed' if strict else 'WARN-only; --strict to fail-close'}; --all for clause_7 full history).")
        print("  → findings route to Lark (EP owner); this nerve reports only, never edits EP.")
    return 1 if (strict and (v7 or (c6.get("available") and c6.get("no_s3_proof")))) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
