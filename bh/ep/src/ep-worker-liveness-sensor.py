#!/usr/bin/env python3
"""Canonical EP worker liveness sensor (read-only runtime join + gated signal emit)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional


WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))).resolve()
PROJECT_ROOT = WORK_ROOT / "Project"
EP_ROOT = PROJECT_ROOT / "ExperimentPipeline"
if str(EP_ROOT) not in sys.path:
    sys.path.insert(0, str(EP_ROOT))

from ep.cli.sensor import load_live_sensor_evidence  # noqa: E402
from ep.cli.control_plane import ControlPlaneService  # noqa: E402
from ep.engine.worker_liveness import (  # noqa: E402
    OFFLINE_ALERT_AFTER_SEC,
    evaluate_worker_liveness,
    load_state,
    save_state,
    state_for_next_tick,
)


BODY_SIGNAL = WORK_ROOT / ".bh" / "scripts" / "bh-body-signal-emit.sh"
DEFAULT_STATE_DIR = WORK_ROOT / ".bh" / "sentinel-state" / "ep-worker-liveness"


def _fixture_or_live(path: Optional[Path]) -> Dict[str, Any]:
    if path is None:
        return load_live_sensor_evidence()
    return json.loads(path.read_text(encoding="utf-8"))


def _add_worker_preflight(evidence: Dict[str, Any], worker: str) -> Dict[str, Any]:
    """Replace the global sensor queue count with the canonical worker-scoped preflight count."""

    enriched = dict(evidence)
    errors = [str(item) for item in (enriched.get("source_errors") or [])]
    try:
        service = ControlPlaneService()
        preflight = service.db.get_worker_workload_preflight(
            worker, local_gpu_total=24000, mutate=False
        )
        if isinstance(preflight, dict):
            enriched["worker_preflight"] = preflight
            enriched["runnable_count"] = int(preflight.get("runnable_count") or 0)
        else:
            errors.append("worker_preflight_invalid_payload")
    except Exception as exc:
        errors.append(f"worker_preflight_failed:{type(exc).__name__}:{exc}")
    enriched["source_errors"] = errors
    return enriched


def _emit(result: Mapping[str, Any], *, recovery: bool, dry_run: bool) -> tuple[bool, str]:
    worker = str(result.get("worker") or "")
    event = "worker_recovered" if recovery else "worker_offline_runnable"
    payload = {
        "worker": worker,
        "status": result.get("status"),
        "last_seen_sec": result.get("last_seen_sec"),
        "offline_duration_sec": result.get("offline_duration_sec"),
        "runnable_count": result.get("runnable_count"),
        "threshold_sec": result.get("offline_threshold_sec"),
        "event": event,
        "note": (
            "worker returned ONLINE; clear the liveness banner"
            if recovery
            else "worker OFFLINE over 30m while runnable work exists; owner must inspect process/log/DB"
        ),
    }
    signal_type = "success" if recovery else "pain"
    severity = "info" if recovery else "critical"
    dedup = f"{worker}:recovery" if recovery else f"{worker}:offline-runnable"
    command = [
        "bash",
        str(BODY_SIGNAL),
        "ep.worker-liveness",
        signal_type,
        json.dumps(payload, ensure_ascii=False, sort_keys=True),
        "--owner",
        "raven",
        "--target",
        "raven",
        "--severity",
        severity,
        "--surface",
        "ep-worker-liveness",
        "--dedup-key",
        dedup,
        "--watermark",
        str(result.get("observed_at_epoch") or int(time.time())),
    ]
    if dry_run:
        command.append("--dry-run")
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    output = (completed.stdout + completed.stderr).strip()
    return completed.returncode == 0, output


def run(args: argparse.Namespace) -> int:
    worker = str(args.worker).strip()
    evidence = _fixture_or_live(Path(args.evidence_json) if args.evidence_json else None)
    if not args.evidence_json:
        evidence = _add_worker_preflight(evidence, worker)
    state_path = Path(args.state_path) if args.state_path else DEFAULT_STATE_DIR / f"{worker}.json"
    previous = load_state(state_path)
    result = evaluate_worker_liveness(
        worker,
        evidence,
        previous_state=previous,
        now_epoch=time.time(),
        offline_threshold_sec=args.threshold_sec,
    )

    signal_output = ""
    signal_ok = True
    event = str(result.get("event") or "none")
    should_emit = event in {"alert", "recovery"} and args.emit
    if should_emit:
        signal_ok, signal_output = _emit(result, recovery=event == "recovery", dry_run=args.dry_run)

    # Never advance the debounce sidecar after a failed real delivery. This keeps
    # the urgent alert retryable on the next cron tick.
    if not args.dry_run and (event not in {"alert", "recovery"} or (should_emit and signal_ok)):
        save_state(state_path, state_for_next_tick(result))

    output = {
        "worker": worker,
        "event": event,
        "status": result.get("status"),
        "last_seen_sec": result.get("last_seen_sec"),
        "runnable_count": result.get("runnable_count"),
        "offline_threshold_sec": result.get("offline_threshold_sec"),
        "banner_active": result.get("banner_active"),
        "state_path": str(state_path),
        "signal_attempted": should_emit,
        "signal_ok": signal_ok,
        "signal_output": signal_output,
        "source_errors": evidence.get("source_errors") or [],
        "dry_run": bool(args.dry_run),
    }
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0 if signal_ok else 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="ep-worker-liveness-sensor")
    parser.add_argument("--worker", default="node-c")
    parser.add_argument("--evidence-json", help="fixture evidence JSON; omit for canonical live EP evidence")
    parser.add_argument("--state-path")
    parser.add_argument("--threshold-sec", type=int, default=OFFLINE_ALERT_AFTER_SEC)
    parser.add_argument("--emit", action="store_true", help="route alert/recovery through bh-body-signal-emit")
    parser.add_argument("--dry-run", action="store_true", help="do not write sidecar; body signal uses dry-run")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
