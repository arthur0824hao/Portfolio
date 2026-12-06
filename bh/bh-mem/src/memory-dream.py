#!/usr/bin/env python3
"""BH Dream memory metabolism nerve.

This is the safe autonomic wrapper for Wren-114. Default cycles are
non-destructive: they produce a metabolism plan, dry-run safe apply, inspect
tiers/cold storage, and log deferred destructive phases for explicit review.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    import yaml
except Exception:
    yaml = None


WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3])).resolve()
def _resolve_mem_py() -> Path:
    """Locate mem.py without hardcoding a skill-tree layer.

    The skill tree was physically layered on 2026-08-05 (91 flat dirs -> root + core/ +
    7 domains), which moved skill-system-memory under system/ and silently broke this
    constant: dream's self-test reported missing-mem-py and the whole memory immune module
    went red. Resolve by probing the known layouts in order instead of pinning one, so the
    next re-layering degrades to "found at the other candidate" rather than a dead path.
    """
    skills_root = WORK_ROOT / "Project" / "BH-skills" / "skills"
    candidates = [
        skills_root / "system" / "skill-system-memory" / "scripts" / "mem.py",  # layered (current)
        skills_root / "skill-system-memory" / "scripts" / "mem.py",  # flat (pre-2026-08-05)
    ]
    candidates.extend(sorted(skills_root.glob("*/skill-system-memory/scripts/mem.py")))
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


MEM_PY = _resolve_mem_py()

# BH.DreamV2.SharedPlanState.20260722: single config source (was a bare, never-forwarded 0.92 CLI
# default here — dead code, since none of plan_cmd/apply_cmd/dedup_cmd below ever passed it on to
# the subprocess they invoke). Fail-open to the historical 0.92 literal if the shared lib is
# unreachable.
sys.path.insert(0, str(WORK_ROOT / ".bh" / "scripts" / "lib"))
try:
    import dream_shared_state as _dream_shared_state
    _DEFAULT_SIMILARITY_THRESHOLD = float(
        _dream_shared_state.load_thresholds()["metabolism_candidate_similarity_threshold"]
    )
except Exception:
    _dream_shared_state = None
    _DEFAULT_SIMILARITY_THRESHOLD = 0.92
LOG_DIR = WORK_ROOT / ".bh" / "sentinel-log" / "memory-dream"
LATEST_PATH = LOG_DIR / "latest.json"
SETTINGS_PATH = WORK_ROOT / ".bh" / "policies" / "memory-dream-runtime-settings.yaml"
STORM_STATE_PATH = LOG_DIR / "storm-guard.json"
DEDUP_REVIEW_QUEUE = LOG_DIR / "dedup-review-queue.jsonl"
DREAM_DIR = WORK_ROOT / ".bh" / "scripts" / "dream"   # Finch-211 Q2: auto-safe noise tag+process phases


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def json_default(value: Any) -> str:
    if isinstance(value, Path):
        return str(value)
    return str(value)


def load_yaml(path: Path) -> dict[str, Any]:
    if yaml is None or not path.exists():
        return {}
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def load_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True, default=json_default)
        handle.write("\n")
    os.replace(tmp_name, path)


def runtime_settings() -> dict[str, Any]:
    data = load_yaml(SETTINGS_PATH)
    return data or {
        "storm_guard": {"failure_inbox_cooldown_seconds": 3600, "state_path": str(STORM_STATE_PATH)},
        "dedup": {
            "review_required": True,
            "auto_merge": False,
            "delete_merged_after_review": True,
            "review_queue_path": str(DEDUP_REVIEW_QUEUE),
        },
    }


def run_cmd(cmd: list[str], timeout: int) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("SKILL_PGDATABASE", "Work-memory")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(WORK_ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "state": "timeout",
            "cmd": cmd,
            "returncode": 124,
            "stdout": (exc.stdout or "")[-2000:],
            "stderr": (exc.stderr or "")[-2000:],
        }
    except Exception as exc:
        return {
            "state": "error",
            "cmd": cmd,
            "returncode": 1,
            "stdout": "",
            "stderr": f"{type(exc).__name__}: {exc}",
        }
    return {
        "state": "ok" if proc.returncode == 0 else "error",
        "cmd": cmd,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-4000:],
    }


def phase(name: str, state: str, detail: str = "", result: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "state": state,
        "detail": detail,
        "result": result or {},
    }


def cycle(args: argparse.Namespace) -> dict[str, Any]:
    started = now_utc()
    settings = runtime_settings()
    dedup_settings = settings.get("dedup") or {}
    phases: list[dict[str, Any]] = []
    # BH.DreamV2.SharedPlanState.20260722: the driver itself never mutates agent_memories (it only
    # orchestrates subprocess phases; mem.py's apply and dream-dedup-resolve.py are the real writers),
    # so it doesn't bump the shared generation — it just reads it before/after so the cycle payload can
    # show whether a downstream phase actually moved shared state (evidence for the isolated-fixture
    # PAT that all four consumers observe the same generation/hash, not four independent notions of it).
    _shared_state_before = _dream_shared_state.read_state() if _dream_shared_state is not None else None
    base = [sys.executable, str(MEM_PY)]  # sys.executable: inherit the psycopg2-capable interpreter (cron PATH lacks it)
    plan_cmd = base + ["metabolism-plan", "--scope", args.scope, "--limit", str(args.limit),
                        "--similarity-threshold", str(args.similarity_threshold)]
    if args.no_semantic:
        plan_cmd.append("--no-semantic")
    phases.append(phase("plan", "running", "metabolism-plan"))
    # Semantic metabolism planning scans the project memory corpus. Give it a
    # dedicated floor rather than degrading the whole cycle at the generic CLI timeout.
    phases[-1]["result"] = run_cmd(plan_cmd, max(args.timeout, 90))
    phases[-1]["state"] = phases[-1]["result"]["state"]

    apply_cmd = base + ["metabolism-apply", "--scope", args.scope, "--limit", str(args.limit), "--safe"]
    _destr = getattr(args, "apply_destructive", False)
    if _destr:
        # Woodpecker-4 Q2=A: exact-dup(content_hash 位元組相同) auto 真刪(可逆 soft-delete + fail-closed
        # bh-destructive-guard count_max=50)。deliberate gate(default off): 只在明列 --apply-destructive 時開。
        # dry-run proof: --safe --apply-destructive --dry-run 正確識別+不實刪(mem 總數不變, 2026-07-04 驗)。
        apply_cmd.append("--apply-destructive")
    if not args.apply:
        apply_cmd.append("--dry-run")
    apply_detail = ("safe+exact-dup-destructive apply" if _destr else "safe apply") + ("" if args.apply else " dry-run")
    phases.append(phase("apply", "running", apply_detail))
    phases[-1]["result"] = run_cmd(apply_cmd, args.timeout)
    phases[-1]["state"] = phases[-1]["result"]["state"]

    tier_cmd = base + ["metabolism-tiers", "--scope", args.scope, "--limit", str(args.limit), "--show-samples"]
    phases.append(phase("tier-promotion", "running", "tier inspect only; cs/ir require explicit directive"))
    phases[-1]["result"] = run_cmd(tier_cmd, args.timeout)
    phases[-1]["state"] = phases[-1]["result"]["state"]

    cold_cmd = base + ["cold-search", "--scope", args.scope, "--limit", str(min(args.limit, 20))]
    phases.append(phase("cold-storage", "running", "cold-search inspect; purge is deliberately not automatic"))
    phases[-1]["result"] = run_cmd(cold_cmd, args.timeout)
    phases[-1]["state"] = phases[-1]["result"]["state"]

    # Finch-211 Q2 (Arthur OK): auto-safe noise pipeline into the dream cron — tag then soft-delete
    # dream_tag='noise' (conservative pattern + reversible soft-delete). --dry-run unless --apply,
    # mirroring the metabolism apply phase. Phase3 review queue stays manual (human-gated, not here).
    tag_cmd = [sys.executable, str(DREAM_DIR / "dream-tagger.py")]
    if not args.apply:
        tag_cmd.append("--dry-run")
    phases.append(phase("noise-tag", "running", "dream-tagger: tag process-start/noise" + ("" if args.apply else " (dry-run)")))
    # ★finch 2026-06-15 (DreamNoiseTagScaleTimeout): noise-tag 是 DB-bound 慢相，全表首輪
    # tag WHERE dream_tag IS NULL。2026-07-11 (DreamBaselinePass) 實測已漲到 ~159s wall / 417 tags
    # (memory 表成長 ~5x)，120s 上限又被砍 → 每次 apply state=degraded。上調至 300s 讓全表首輪完成
    # (之後 untagged 集合縮小→快)。深層查詢優化(index/SQL 預篩)仍另 WPT。
    phases[-1]["result"] = run_cmd(tag_cmd, max(args.timeout, 300))
    phases[-1]["state"] = phases[-1]["result"]["state"]

    # Finch.BH.MemoryDreamBoundedApplySingleEntryRepair.20260725: --limit was accepted by this cycle's
    # own CLI but never forwarded to dream-processor.py's real-apply path, which ran 5 unconditional,
    # unbounded UPDATEs regardless (already-triggered incident: 9 rows soft-deleted unbounded this
    # session; memory:57596/57600). dream-processor.py's bare invocation now fails closed on purpose
    # (that capability was removed, not just gated) -- real apply is plan (bounded by --limit,
    # CAS-snapshotted on mutation_generation) then apply-plan (mutates ONLY the exact manifest rows,
    # refusing any row whose generation moved since the plan).
    if not args.apply:
        proc_cmd = [sys.executable, str(DREAM_DIR / "dream-processor.py"), "--dry-run"]
        phases.append(phase("noise-process", "running", "dream-processor: soft-delete dream_tag=noise (reversible) (dry-run)"))
        phases[-1]["result"] = run_cmd(proc_cmd, args.timeout)
        phases[-1]["state"] = phases[-1]["result"]["state"]
    else:
        plan_path = str(LOG_DIR / f"processor-plan-{os.getpid()}.json")
        plan_cmd2 = [sys.executable, str(DREAM_DIR / "dream-processor.py"),
                     "--plan", plan_path, "--limit", str(args.limit)]
        phases.append(phase("noise-process-plan", "running", "dream-processor: bounded manifest plan"))
        phases[-1]["result"] = run_cmd(plan_cmd2, args.timeout)
        phases[-1]["state"] = phases[-1]["result"]["state"]

        apply_plan_cmd = [sys.executable, str(DREAM_DIR / "dream-processor.py"), "--apply-plan", plan_path]
        phases.append(phase("noise-process-apply", "running",
                             "dream-processor: apply exactly the planned manifest (CAS-checked on mutation_generation)"))
        if phases[-2]["state"] == "ok":
            phases[-1]["result"] = run_cmd(apply_plan_cmd, args.timeout)
            phases[-1]["state"] = phases[-1]["result"]["state"]
        else:
            phases[-1]["state"] = "deferred"
            phases[-1]["result"] = {"state": "deferred", "reason": "plan phase did not succeed; refusing to apply"}

    # Woodpecker-4 Q2=A part-a (safe half): semantic review-class dedup → dream-dedup-review.py
    # surface 進 dedup-review-queue.jsonl + 單一 aggregate WPT owner=finch(人審 survivor/summary 後才 merge,
    # ★不 auto 刪, mem.py policy: semantic 需 reviewed survivor)。--dry-run unless --apply(mirror noise phases)。
    # ★exact-dup(content_hash 相同) 的 auto 真刪是另一支(destructive, metabolism-apply --apply-destructive +
    #   fail-closed guard), 尚未接進 cycle — 待 dry-run proof(Q2 剩項; 見 mem33091)。舊 dedup-vector 死殼(deferred
    #   空record, 呼叫任何東西都沒有)已由此真 phase 取代。dedup_settings 仍記進 detail 供 review-gate 追溯。
    dedup_cmd = [sys.executable, str(DREAM_DIR / "dream-dedup-review.py"), "--scope", args.scope, "--limit", str(args.limit)]
    # BH.DreamV2.SharedPlanState.20260722: forward the shared config's precision threshold instead of
    # letting dream-dedup-review.py fall back to its own separately-hardcoded "0.93" literal — single
    # source of truth. This is a DIFFERENT number from args.similarity_threshold on purpose (broad-recall
    # candidate generation vs precision post-filter for the human review queue; see
    # .bh/config/dream-shared-thresholds.yaml for the full rationale) — do not collapse them.
    if _dream_shared_state is not None:
        try:
            _precision = _dream_shared_state.load_thresholds()["dedup_review_precision_threshold"]
            dedup_cmd += ["--min-similarity", str(_precision)]
        except Exception:
            pass
    if args.apply:
        dedup_cmd.append("--apply")
    phases.append(phase(
        "dedup-vector",
        "running",
        "semantic review-class → dedup-review-queue + aggregate WPT (human survivor-select; NO auto-delete)" + ("" if args.apply else " (dry-run)"),
        {
            "similarity_threshold": args.similarity_threshold,
            "review_required": bool(dedup_settings.get("review_required", True)),
            "review_queue": str(DEDUP_REVIEW_QUEUE),
            "exact_dup_auto_delete": "deferred — destructive path (metabolism-apply --apply-destructive) not yet wired; needs dry-run proof",
        },
    ))
    # semantic 相似度掃描 DB-heavy(同 noise-tag)，給較大 timeout 免 rc124(實測預設 30s 差一點)。
    phases[-1]["result"] = run_cmd(dedup_cmd, max(args.timeout, 180))
    phases[-1]["state"] = phases[-1]["result"]["state"]

    # P-finch-356 Q2=A: staleness-scan as dream phase (高引用優先=importance>=8 排序; flag 進同一
    # review queue 人工裁定, 非自動刪 — 對齊 dedup-vector 的 human-gated 邊界)。--write-queue 僅 --apply。
    stale_cmd = [sys.executable, str(DREAM_DIR / "staleness-scan.py"), "--limit", "60"]
    if args.apply:
        stale_cmd.append("--write-queue")
    phases.append(phase("staleness-scan", "running",
                        "high-importance memory citation 真偽 → flag stale 進 review queue" + ("" if args.apply else " (dry-run)")))
    phases[-1]["result"] = run_cmd(stale_cmd, args.timeout)
    phases[-1]["state"] = phases[-1]["result"]["state"]

    failed = [row for row in phases if row["state"] in {"error", "timeout"}]
    state = "degraded" if failed else ("watch" if any(row["state"] == "deferred" for row in phases) else "ok")
    _shared_state_after = _dream_shared_state.read_state() if _dream_shared_state is not None else None
    payload = {
        "schema_version": 1,
        "id": "BH.cron.memory-dream",
        "state": state,
        "mode": "apply" if args.apply else "dry-run",
        "generated_at": now_utc().isoformat(timespec="seconds"),
        "started_at": started.isoformat(timespec="seconds"),
        "scope": args.scope,
        "limit": args.limit,
        "phases": phases,
        "summary": {
            "ok": sum(1 for row in phases if row["state"] == "ok"),
            "deferred": sum(1 for row in phases if row["state"] == "deferred"),
            "failed": len(failed),
            "log_dir": str(LOG_DIR),
        },
        "settings": str(SETTINGS_PATH),
        "anti_storm": {
            "failure_inbox_cooldown_seconds": int((settings.get("storm_guard") or {}).get("failure_inbox_cooldown_seconds") or 3600),
            "state_path": str(STORM_STATE_PATH),
        },
        "shared_state": {
            "before": _shared_state_before,
            "after": _shared_state_after,
            "moved": bool(
                _shared_state_before is not None
                and _shared_state_after is not None
                and _shared_state_before.get("generation") != _shared_state_after.get("generation")
            ),
        },
    }
    write_cycle(payload)
    write_dedup_review(payload)
    if failed:
        maybe_inbox_failure(payload, args.no_inbox)
    return payload


def write_dedup_review(payload: dict[str, Any]) -> None:
    # finch-356 dream MechanismLanding fix: dedup-vector 目前恆 deferred(human-gated, 不產候選),
    # 過去每 cycle 仍無條件 append 一條 "review-required" cron-marker → 61 條 noise 灌爆 review queue
    # (真 dedup/staleness 候選由 staleness-scan --write-queue 自己寫)。guard: dedup-vector 無真候選
    # (deferred / auto_merge=False 且無 pairs)時 skip，不寫 per-run marker。
    dv = next((p for p in payload.get("phases", []) if p.get("name") == "dedup-vector"), None)
    if dv is not None and dv.get("state") == "deferred":
        return  # 無候選，不寫 marker（避免 cron-marker noise 累積）
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    row = {
        "generated_at": payload.get("generated_at"),
        "id": payload.get("id"),
        "state": "review-required",
        "reason": "Wren-114 Q4 Arthur amendment: agent must review before merge; delete merged memory only after explicit review.",
        "source_latest": str(LATEST_PATH),
        "similarity_threshold": next(
            (
                phase.get("result", {}).get("similarity_threshold")
                for phase in payload.get("phases", [])
                if phase.get("name") == "dedup-vector"
            ),
            None,
        ),
    }
    with DEDUP_REVIEW_QUEUE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")



def maybe_inbox_failure(payload: dict[str, Any], no_inbox: bool) -> None:
    if no_inbox:
        return
    failed = [row for row in payload.get("phases", []) if row.get("state") in {"error", "timeout"}]
    print("BLOCKED memory-dream Thread to Finch: service has no attributable registered Agent "
          "sender or issued WPT request-id; failure remains in cycle log "
          f"{LATEST_PATH}, state={payload.get('state')}, phases="
          f"{','.join(str(row.get('name')) for row in failed)}", file=sys.stderr)


def write_cycle(payload: dict[str, Any]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day_path = LOG_DIR / f"{now_utc().date().isoformat()}.jsonl"
    line = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=json_default)
    with day_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    LATEST_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=json_default) + "\n", encoding="utf-8")


def status() -> dict[str, Any]:
    if not LATEST_PATH.exists():
        return {
            "schema_version": 1,
            "id": "BH.cron.memory-dream",
            "state": "missing",
            "latest": str(LATEST_PATH),
            "log_dir": str(LOG_DIR),
        }
    try:
        payload = json.loads(LATEST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "schema_version": 1,
            "id": "BH.cron.memory-dream",
            "state": "degraded",
            "reason": f"bad-latest-json:{exc}",
            "latest": str(LATEST_PATH),
        }
    generated = str(payload.get("generated_at") or "")
    return {
        "schema_version": 1,
        "id": "BH.cron.memory-dream",
        "state": payload.get("state", "unknown"),
        "latest": str(LATEST_PATH),
        "generated_at": generated,
        "summary": payload.get("summary", {}),
    }


def self_test() -> int:
    failures: list[str] = []
    if not MEM_PY.exists():
        failures.append(f"missing-mem-py:{MEM_PY}")
    if WORK_ROOT.name != "Work":
        failures.append(f"bad-work-root:{WORK_ROOT}")
    settings = runtime_settings()
    if not (settings.get("dedup") or {}).get("review_required", True):
        failures.append("dedup-review-required-disabled")
    if not SETTINGS_PATH.exists():
        failures.append(f"missing-settings:{SETTINGS_PATH}")
    if failures:
        print("FAIL " + " ".join(failures))
        return 1
    print("PASS memory-dream self-test")
    return 0


def emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=json_default))
        return
    print(f"{payload.get('id', 'memory-dream')} state={payload.get('state')} latest={payload.get('latest', LATEST_PATH)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cycle = sub.add_parser("cycle")
    p_cycle.add_argument("--apply", action="store_true", help="Run mem.py metabolism-apply --safe without --dry-run.")
    p_cycle.add_argument("--apply-destructive", action="store_true",
                         help="Woodpecker-4 Q2=A: apply-phase 加 --apply-destructive 讓 exact-dup(content_hash 相同) auto "
                              "真刪(可逆 soft-delete + fail-closed guard)。★deliberate gate(default off, P-Finch-298): 需明列此 flag; "
                              "只影響 content_hash 位元組完全相同者, semantic 仍 held。dry-run(無 --apply)不實刪。")
    p_cycle.add_argument("--scope", choices=["global", "project", "session"], default="project")
    p_cycle.add_argument("--limit", type=int, default=50)
    p_cycle.add_argument("--timeout", type=int, default=30)
    p_cycle.add_argument("--no-semantic", action="store_true", default=False,
                         help="W61 Q1=A semantic-phase-revive (raven review): was default=True so store_true "
                              "could NEVER be turned off -> semantic candidate supply was PERMANENTLY suppressed. "
                              "Now default=False: semantic supply is ON; candidates flow ONLY to the review-class "
                              "dedup phase (human survivor-select, NO auto-delete). Pass --no-semantic to opt back out.")
    p_cycle.add_argument("--similarity-threshold", type=float, default=_DEFAULT_SIMILARITY_THRESHOLD,
                         help="metabolism-plan semantic-candidate broad-recall threshold, forwarded to "
                              "mem.py metabolism-plan --similarity-threshold (BH.DreamV2.SharedPlanState.20260722: "
                              "was declared here but never actually forwarded to any downstream call — dead flag).")
    p_cycle.add_argument("--no-inbox", action="store_true")
    p_cycle.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true")

    sub.add_parser("self-test")

    args = parser.parse_args(argv)
    if args.cmd == "self-test":
        return self_test()
    if args.cmd == "status":
        emit(status(), args.json)
        return 0
    if args.cmd == "cycle":
        emit(cycle(args), args.json)
        return 0
    raise AssertionError(args.cmd)


if __name__ == "__main__":
    raise SystemExit(main())
