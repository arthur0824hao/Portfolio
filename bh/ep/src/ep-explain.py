#!/usr/bin/env python3
"""ep-explain — EP claim/runnable EXPLAIN SURFACE (Arthur P-aster-402 Q1=A; Lark 2026-07-08).

Answers "why is this row (not) runnable / (not) claimed on worker X?" in ONE view, instead of the
scattered per-gate manual probing (get_worker_workload_preflight blocked_names + _claim_allowed_for_worker
+ raw row state) that caused repeated mis-diagnosis. For a worker it lists every NEEDS_RERUN candidate +
any RUNNING rows and, per row: runnable?, the blocking gate (retry/preprocess/payload/vram/preferred/
allow_local_fallback), the local-vs-pod-relevant fields (preferred_worker, allow_pod, allow_local_fallback),
retry n/max, preprocess_stage, and est_mem vs the worker's VRAM tier.

Usage:
  bh ep-explain [--worker node-x] [--gpu-total-mb 24576] [--json]
  (no --worker: explains the online local workers it can resolve)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EP_ROOT = Path("<WORK_ROOT>/Project/ExperimentPipeline")
if str(EP_ROOT) not in sys.path:
    sys.path.insert(0, str(EP_ROOT))


# get_runnable PG fn excludes these error_types (its `error_type NOT IN (...)`). A NULL-pref row carrying one
# is blocked by the ERROR, not by being unpinned — get_runnable already includes NULL preferred_worker
# (`OR NULLIF(TRIM(preferred_worker),'') IS NULL`). Surfacing the real cause kills the reason-vs-actual
# divergence that mis-diagnosed the phantom autonomous-placement "bug" (Lark 2026-07-11, Aster mem35555).
_GET_RUNNABLE_EXCLUDED_ERRORS = frozenset({
    "MANUAL_STOP", "MANUAL_FREEZE", "SUBMIT_CONTRACT_REJECTED", "PAYLOAD_PROOF_MISSING",
    "VRAM_PROOF_REQUIRED", "REPAIR_REQUIRED", "ARTIFACT_MISSING", "METRIC_MISSING",
    "RUN_DETAIL_INCOMPLETE", "STUDY_METRIC_DEGENERATE", "SCRIPT_ERROR", "GENE_CONTRACT",
    "LAUNCH_SCRIPT_ERROR", "ZOMBIE", "PID_MISSING", "STALE_LOCK", "SALVAGE_CAP_EXCEEDED",
})


# ★RETIRED is terminal-FINAL, not a repairable gate. Derived from EP's canonical set so this surface
# cannot drift from the lanes it is supposed to explain (Lark 2026-07-14, P0 mem37812: RETIRED had been
# wired into exactly one of six lanes, and `bh ep-explain node-c 10240` duly called a retired row runnable).
try:
    import sys as _sys
    _sys.path.insert(0, "<WORK_ROOT>/Project/ExperimentPipeline")
    from ep.engine.db_registry import NON_RUNNABLE_ERROR_TYPES as _EP_CANON
    _GET_RUNNABLE_EXCLUDED_ERRORS = set(_EP_CANON)
except Exception:                        # EP not importable — keep whatever this module already defined
    _GET_RUNNABLE_EXCLUDED_ERRORS = set(_GET_RUNNABLE_EXCLUDED_ERRORS) | {"RETIRED"}


def _classify_reason(*, name, is_runnable, status, wid, pref, worker_id, rc, mx, pp, est,
                     alf, error_type, gpu_total_mb, blocked, is_true_oom=False, local_rerun_forbidden=False):
    """Why is `name` not runnable on `worker_id`? Pure (no DB) so it is unit-testable. Order matters:
    an excluded error_type (get_runnable's NOT IN) outranks preferred_worker reasoning, and a NULL-pref
    row is NEVER labelled "needs a pin" (get_runnable includes NULL-pref) — its residual block is the
    est_mem-vs-heartbeat VRAM gate. Aster mem35555 acceptance.

    ★Lark 2026-07-20 (Shrike.Experiment.OvernightNoRunIncidentAudit.20260720, memory:45463): is_true_oom
    and local_rerun_forbidden (extra.launch_contract.local_rerun_forbidden / .runpod_only, the same
    predicate db_registry._runpod_only_local_forbidden checks) were NOT checked at all before this fix —
    a row blocked by either fell all the way through to the generic "unpinned_getrunnable_vram_or_
    heartbeat_gate" label, which is actively misleading: it reads as "this needs a VRAM/heartbeat wiring
    fix" when the true, already-recorded reason is a confirmed true-OOM history or a deliberate paid-only
    policy marker — neither of which this surface (or its caller) is authorized to clear. Both checks are
    placed early, ahead of the VRAM/preprocess/payload gates, because they are hard, already-decided
    states (same rank class as RETIRED above), not soft admission gates a caller might still resolve."""
    if is_runnable:
        return "runnable"
    if status == "RUNNING":
        return f"running_on:{wid}"
    # ★RETIRED outranks every other reason. The row is over — labelling it "retry_exhausted:2/1" or
    # "vram_or_heartbeat_gate" sends the next reader chasing a repair for an experiment that no longer
    # exists on disk. That is not a smaller bug than calling it runnable; it is the same bug, quieter.
    if str(error_type).strip().upper() == "RETIRED":
        return "retired"
    if bool(is_true_oom):
        return "true_oom_confirmed(needs_retry_clear,outside_this_surfaces_authority)"
    if bool(local_rerun_forbidden):
        return "local_rerun_forbidden(deliberate_paid_only_policy)"
    if rc >= mx and mx > 0:
        return f"retry_exhausted:{rc}/{mx}"
    if name in blocked["preprocess_sync"]:
        return f"preprocess_sync(stage={pp or 'null'})"
    if name in blocked["payload_proof"]:
        return "payload_proof_missing"
    _unpinned = not (pref and str(pref).strip())
    _est_int = None
    try:
        if est not in (None, ""):
            _est_int = int(est)
    except (TypeError, ValueError):
        _est_int = None
    # ★Lark 2026-07-20 (Shrike.Experiment.OvernightNoRunIncidentAudit.20260720 follow-up,
    # Lark.EP.EpExplainResidualVramReason.20260720, memory:45579): blocked["vram"] is populated upstream
    # by get_worker_workload_preflight via the runpod-lane-only VRAM check (_runpod_vram_admission_block),
    # which short-circuits to not-blocked for any row that doesn't target the runpod payload lane — i.e.
    # every genuinely-unpinned row, no matter how oversized. A row like YUSHAN_MLED_FF_random384_
    # F2on_F3on_S42 (est_peak_mb=30846, well over a local worker's ceiling) was falling through to the
    # generic label instead of the vram reason it actually has. Scoped to unpinned rows only (mem35555's
    # own principle: a pinned row's residual block is the pin, not this worker's VRAM — see
    # test_pinned_row_genuinely_oversize_is_not_mislabeled_vram) and to a genuine numeric excess, not a
    # missing/unparseable estimate (insufficient_vram_proof stays a separate, unlabeled case here).
    if name in blocked["vram"] or (
        _unpinned and _est_int is not None and gpu_total_mb and _est_int > int(gpu_total_mb)
    ):
        return f"vram(est={est or '?'}>{gpu_total_mb})"
    if pref and str(pref) != worker_id and str(pref).startswith("runpod") and not (str(alf).lower() == "true"):
        return f"preferred_worker_restriction(pref={pref},alf={alf})"
    if pref and str(pref).strip() and str(pref) != worker_id:
        return f"pinned_to_other:{pref}"
    if str(error_type).strip().upper() in _GET_RUNNABLE_EXCLUDED_ERRORS:
        return f"error_excluded:{str(error_type).strip()}"
    if not (pref and str(pref).strip()):
        return "unpinned_getrunnable_vram_or_heartbeat_gate"
    return "not_in_worker_scope"


def _rows_for_worker(db, worker_id: str, gpu_total_mb: int):
    """Return the explain rows for one worker."""
    pf = db.get_worker_workload_preflight(worker_id, local_gpu_total=gpu_total_mb, mutate=False)
    runnable = set(pf.get("runnable_names") or [])
    blocked = {
        "preprocess_sync": set(pf.get("preprocess_sync_blocked_names") or []),
        "payload_proof": set(pf.get("payload_proof_blocked_names") or []),
        "vram": set(pf.get("vram_blocked_names") or []),
    }
    # candidate universe: NEEDS_RERUN + RUNNING rows (RUNNING shown for context)
    from ep.engine.db_registry import get_conn, _runpod_only_local_forbidden
    out = []
    with get_conn(db.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT name, status::text, worker_id, preferred_worker, allow_pod,
                          COALESCE(retry_count,0), COALESCE(max_retries,0),
                          COALESCE(preprocess_stage,''), COALESCE(cache_status,''),
                          extra->>'allow_local_fallback',
                          extra->'memory_contract'->>'est_mem_decision_mb',
                          COALESCE(error_type,''), COALESCE(is_true_oom, FALSE), extra
                   FROM exp_registry.experiments
                   WHERE status IN ('NEEDS_RERUN','RUNNING')
                   ORDER BY status, display_order, id""",
            )
            for r in cur.fetchall() or []:
                (name, status, wid, pref, allow_pod, rc, mx, pp, cache, alf, est, error_type,
                 is_true_oom, extra) = r
                # only rows relevant to this worker (preferred match / null / runpod-generic-ish) or RUNNING on it
                is_runnable = name in runnable
                reason = _classify_reason(
                    name=name, is_runnable=is_runnable, status=status, wid=wid, pref=pref,
                    worker_id=worker_id, rc=rc, mx=mx, pp=pp, est=est, alf=alf,
                    error_type=error_type, gpu_total_mb=gpu_total_mb, blocked=blocked,
                    is_true_oom=is_true_oom,
                    local_rerun_forbidden=_runpod_only_local_forbidden(extra),
                )
                out.append({
                    "name": name, "status": status, "runnable": is_runnable, "reason": reason,
                    "preferred_worker": pref, "allow_pod": allow_pod,
                    "allow_local_fallback": alf, "retry": f"{rc}/{mx}",
                    "preprocess_stage": pp or None, "est_mem_mb": est,
                })
    return {"worker": worker_id, "gpu_total_mb": gpu_total_mb,
            "runnable_count": pf.get("runnable_count"), "rows": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", default="node-x")
    ap.add_argument("--gpu-total-mb", type=int, default=24576)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from ep.engine.db_registry import DBExperimentsDB
    db = DBExperimentsDB()
    data = _rows_for_worker(db, args.worker, args.gpu_total_mb)

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"EP explain — worker={data['worker']} gpu_total_mb={data['gpu_total_mb']} "
          f"runnable_count={data['runnable_count']}")
    print(f"{'RUN':3} {'name':52} {'reason':40} {'pref':9} {'ap':2} {'alf':5} {'retry':6} {'prep':9}")
    for row in data["rows"]:
        print(f"{'✓' if row['runnable'] else '·':3} {str(row['name'])[:52]:52} "
              f"{str(row['reason'])[:40]:40} {str(row['preferred_worker'] or '-')[:9]:9} "
              f"{('Y' if row['allow_pod'] else 'n'):2} {str(row['allow_local_fallback'] or '-')[:5]:5} "
              f"{row['retry']:6} {str(row['preprocess_stage'] or '-')[:9]:9}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
