"""Hang-watchdog exact-reason projection router.

Finch.Host.HangWatchdogTypedFailurePolicyRepair.20260726 step5 (WB projection
half). Arthur answered P-finch-hang-watchdog-typed-matrix-deploy-acceptance
2026-07-26 (mem:58381): Q1 permanently rejects any sudo-requiring deploy of
the typed matrix onto the live root-owned /opt/hang-watchdog/hang-watchdog.sh
("禁止任何需要sudo的 請找別的方法") -- so reboot-receipts.jsonl under
/var/lib/hang-watchdog/ (only ever written by the NEW typed hang-watchdog.sh,
which will now never be deployed there) is DEAD and will never populate.

Instead this route reads the no-root, read-only, post-hoc classifier's own
durable output (.bh/scripts/host/hang-watchdog-forensic-classifier.py ->
.bh/sentinel-log/hang-watchdog-typed-classification.jsonl), which reclassifies
every world-readable /var/log/hang-watchdog/<epoch>/ capture the LIVE
(unmodified) watchdog has ever produced -- "decide to reboot" (live root
script, untouched) stays fully separate from "explain why it rebooted" (this
projection). No write path: forensic/observability only.

Endpoints:
  GET /api/hang-watchdog/status   armed flag (Layer-3 live watchdog activity),
                                   circuit-breaker (DISABLED) state, last N
                                   typed classifications from the no-root
                                   classifier, per-class live consecutive-
                                   failure counters if readable.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

STATE_DIR = Path(os.environ.get("HANG_WD_STATE_DIR", "/var/lib/hang-watchdog"))
RUN_DIR = Path(os.environ.get("HANG_WD_RUN_DIR", "/run/hang-watchdog"))
REBOOT_LOG = STATE_DIR / "reboots.log"
DISABLED_FLAG = STATE_DIR / "DISABLED"
# Data root: the env WORK_ROOT when the code runs from a separate checkout (WB_CODE_ROOT), else the repo root.
WORK_ROOT = Path(os.environ.get("WORK_ROOT") or Path(__file__).resolve().parents[5]).resolve()
CLASSIFICATION_LOG = WORK_ROOT / ".bh" / "sentinel-log" / "hang-watchdog-typed-classification.jsonl"
CLASSES = ("gpu", "nfs-rpc", "dstate-other", "rootfs", "mem", "service")


def _read_classifications(limit: int) -> list[dict[str, Any]]:
    if not CLASSIFICATION_LOG.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = CLASSIFICATION_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"raw": line, "parse_error": True})
    out.reverse()  # newest first
    return out


def _live_class_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for cls in CLASSES:
        p = RUN_DIR / f"consecutive_failures.{cls}"
        try:
            counts[cls] = int(p.read_text().strip())
        except (OSError, ValueError):
            counts[cls] = 0
    return counts


def create_hang_watchdog_router(require_admin) -> APIRouter:
    router = APIRouter()

    @router.get("/api/hang-watchdog/status")
    def status(request: Request):
        require_admin(request)
        armed = STATE_DIR.is_dir() and REBOOT_LOG.is_file()
        disabled_reason = None
        if DISABLED_FLAG.is_file():
            try:
                disabled_reason = DISABLED_FLAG.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                disabled_reason = "(unreadable)"
        classifications = _read_classifications(20)
        return {
            "armed": armed,
            "deploy_disposition": (
                "Arthur 2026-07-26 (mem:58381): sudo deploy of the typed matrix onto the live "
                "root-owned watchdog is permanently rejected ('禁止任何需要sudo的 請找別的方法'). "
                "Typed reasons come from the no-root forensic-classifier below instead, never from "
                "the live watchdog itself."
            ),
            "classifier_records_available": len(classifications) > 0,
            "note": None if armed else (
                "hang-watchdog state directory not found or unreadable from this process."
            ),
            "circuit_breaker_tripped": DISABLED_FLAG.is_file(),
            "circuit_breaker_reason": disabled_reason,
            "recent_typed_classifications": classifications,
            "live_consecutive_failure_counts": _live_class_counts() if RUN_DIR.is_dir() else None,
        }

    return router
