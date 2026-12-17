"""Bounded diagnostic probe resource-status router.

Finch.BH.BoundedDiagnosticProbeRuntime.20260726 step4 (WB status wiring half;
the PAT half is bounded_run.py's own --self-test, 9/9).

Read-only VIEW over the typed resource receipts bounded_run_with_receipt()
(.bh/scripts/lib/bounded_run.py) attaches to every bh-immune-test-root.py
module run (the WPT's highest-priority migration target: an hourly cron
sweep launching 40+ subprocess suites, now orphan-safe and RSS-observed).
Reads the same .bh/sentinel-log/immune-test/latest.json the immune-test
system already writes -- no new state, no write path.

Endpoints:
  GET /api/bounded-probe/status   per-module peak RSS / duration / whether
                                   any ceiling fired, from the most recent
                                   hourly immune-test-root sweep.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

LATEST = Path("<WORK_ROOT>/.bh/sentinel-log/immune-test/latest.json")


def _read_latest() -> dict[str, Any] | None:
    if not LATEST.is_file():
        return None
    try:
        return json.loads(LATEST.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _host_sections(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{host: section}. latest.json is host-keyed (two hosts sweep the same NFS tree).

    ★This view MUST fan out per host rather than read the top-level `modules` rollup.
    That rollup is worst-of across hosts and keeps ONE row per module, which is the right
    answer for "is the fleet red" and the wrong one here: this endpoint reports peak RSS
    and duration, so collapsing two hosts to one row would silently drop half the
    measurements and present the survivor as if it were the whole sweep. Pre-host-keying
    files have no `hosts` key and are read as the single producer they were.
    """
    hosts = payload.get("hosts")
    if isinstance(hosts, dict) and hosts:
        return {str(h): s for h, s in hosts.items() if isinstance(s, dict)}
    return {str(payload.get("host") or ""): payload}


def create_bounded_probe_status_router(require_admin) -> APIRouter:
    router = APIRouter()

    @router.get("/api/bounded-probe/status")
    def status(request: Request):
        require_admin(request)
        payload = _read_latest()
        if payload is None:
            return {
                "ok": False,
                "note": "no immune-test-root sweep has run yet (or latest.json is unreadable) "
                        "-- resource receipts only exist once a sweep completes",
                "modules": [],
            }
        sections = _host_sections(payload)
        modules = []
        any_limited = False
        for host, section in sorted(sections.items()):
            for m in section.get("modules", []):
                rr = m.get("resource_receipt") or {}
                limited = bool(rr.get("rss_limited") or rr.get("cpu_limited"))
                any_limited = any_limited or limited
                modules.append({
                    "module": m.get("module"),
                    "host": m.get("host") or host or None,
                    "state": m.get("state"),
                    "peak_rss_mb": rr.get("peak_rss_mb"),
                    "duration_sec": rr.get("duration_sec"),
                    "rss_limited": bool(rr.get("rss_limited")),
                    "cpu_limited": bool(rr.get("cpu_limited")),
                    "has_receipt": bool(rr),
                })
        modules.sort(key=lambda x: (x["peak_rss_mb"] is None, -(x["peak_rss_mb"] or 0)))
        return {
            "ok": True,
            "sweep_generated_at": payload.get("generated_at"),
            "sweep_state": payload.get("state"),
            # ★per-host, so a host that stopped sweeping is visible as an absence here too
            "hosts": sorted(h for h in sections if h),
            "sweep_generated_at_by_host": {h: s.get("generated_at") for h, s in sorted(sections.items()) if h},
            # NOTE: one row per (module, host) — this is a resource view, not a verdict view
            "module_count": len(modules),
            "modules_with_receipt": sum(1 for m in modules if m["has_receipt"]),
            "any_resource_ceiling_fired": any_limited,
            "modules": modules,
        }

    return router
