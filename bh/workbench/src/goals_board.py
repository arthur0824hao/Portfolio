"""Goals board canonical WPT true-root read model — API wiring.

Woodpecker.Workbench.WBGoalsBoardContractAImplementation.20260801 step 1/4
(Raven husk-off -> woodpecker takeover; row anchors the former active
WBExamGoalsBoardAndStrip). Read-only view over the live active WPT set,
grouped by the STRUCTURAL "true root" of each lineage -- computed fresh on
every call by TUI/backend/backend.py's compute_goals_board(), which itself
consumes _build_wpt_tree()'s existing orphan-becomes-root contract (a row
whose nominal parent is done/pruned/missing from the active set is treated
exactly like a row with no parent: it re-roots at depth 0). See that
module's compute_goals_board() docstring for the full rationale, and its
self-test for the PAT (`python3 backend.py self-test`, exercises the real
_build_wpt_tree -> compute_goals_board chain, not the grouping function in
isolation).

This is a DIFFERENT, additive concept from the existing /api/wpt2/graph's
_wpt2_root_for keyword classifier (server.py) -- that one target-labels
rows into the WPT-v2-design's Arthur-approved 4 delivery-line goal_roots
(.bh/docs/wpt-v2-pool-design.md); this endpoint does not touch, replace, or
compete with that decided concept. It answers a narrower question a Goals
board also needs: "which rows, right now, sit at the top of a still-active
lineage" -- with no keyword guessing and nothing to go stale between reads.

Endpoint:
  GET /api/goals-board   canonical true-root clusters over the live active
                          WPT set (owner/status breakdown per root).

Steps 2-4 of the row (board UI, cache-bust, visual receipt) are follow-on
work once a UI consumes this read model; this file only lands the read
model + its route (step 1/4).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[3])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402
WORK_ROOT = bh_body.WORK_ROOT  # was a retired-host default when WORK_ROOT was unset
_TUI_BACKEND_DIR = Path(__file__).resolve().parents[3] / "TUI" / "backend"  # intra-Workbench
_WPT_TSV = WORK_ROOT / ".bh" / "sentinel-state" / "aster-active-plans.tsv"


def _compute_goals_board() -> dict[str, Any]:
    """Run the read model in a fresh subprocess (same isolation idiom the
    neighbouring /api/wpt2/graph route already uses for TUI/backend.py --
    keeps this FastAPI process's sys.modules untouched by the TUI module's
    own imports/side effects)."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", f"""
import sys; sys.path.insert(0, '{_TUI_BACKEND_DIR}')
from backend import load_wpt_plans, compute_goals_board
import json
print(json.dumps(compute_goals_board(load_wpt_plans(active_only=True)), default=str))
"""],
            cwd=str(WORK_ROOT), text=True, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=10, check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {
                "ok": False,
                "note": "goals-board read model subprocess failed or produced no output",
                "stderr": proc.stderr[-2000:] if proc.stderr else "",
                "root_count": 0,
                "total_items": 0,
                "roots": [],
            }
        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            return {
                "ok": False,
                "note": "goals-board read model returned a non-object payload",
                "root_count": 0,
                "total_items": 0,
                "roots": [],
            }
        return payload
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "note": f"goals-board read model raised {type(exc).__name__}: {exc}",
            "root_count": 0,
            "total_items": 0,
            "roots": [],
        }


def create_goals_board_router(require_admin) -> APIRouter:
    router = APIRouter()

    @router.get("/api/goals-board")
    def goals_board(request: Request):
        require_admin(request)
        payload = _compute_goals_board()
        source_exists = _WPT_TSV.is_file()
        try:
            source_mtime_ns = _WPT_TSV.stat().st_mtime_ns if source_exists else None
        except OSError:
            source_mtime_ns = None
        payload["source"] = "wpt-true-root-read-model"
        payload["source_path"] = str(_WPT_TSV)
        payload["source_exists"] = source_exists
        payload["source_mtime_ns"] = source_mtime_ns
        payload["read_only"] = True
        return payload

    return router
