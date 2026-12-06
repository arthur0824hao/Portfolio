"""EP Analytics MVP endpoints (P-Lark-27 Phase B, Arthur 2026-05-29 Q2=A).

Read-only router over the `exp_analytics` materialized-view layer
(migration 20260529_create_exp_analytics_mvp.sql). EP-data logic owned by
Lark per ICD Q4=A owner split; the Analytics tab UI (Plotly) is Finch.

Deps are injected (db_cursor, require_admin) the same way create_pipeline_router
takes its hooks, so server.py only needs a 1-line include_router.

Endpoints (all GET, admin-gated):
  /api/ep/analytics/configs    rollup table (mean/std/min/max/n_seeds)
  /api/ep/analytics/curves     epoch overlay (per config_key, mean+std band)
  /api/ep/analytics/pareto     f1 vs peak_mb frontier
  /api/ep/analytics/run-diff   field-level diff of two runs
  /api/ep/analytics/runs       list/filter individual runs
  /api/ep/analytics/refresh    (POST) REFRESH all 4 MV — utility beyond the 5
"""
from __future__ import annotations

import decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

EP_DB = "ExperimentPipeline-database"
_MVS = ("mv_config_rollup", "mv_epoch_rollup", "mv_pareto", "mv_run_diff_cache")


def _jsonable(value: Any) -> Any:
    """Decimal → float so JSONResponse can serialize numeric aggregates."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    return value


def _rows(cur) -> list[dict[str, Any]]:
    # db_cursor yields a RealDictCursor → each row is already a dict-like RealDictRow.
    return [{k: _jsonable(v) for k, v in row.items()} for row in cur.fetchall()]


def create_ep_analytics_router(db_cursor, require_admin) -> APIRouter:
    router = APIRouter()

    @router.get("/api/ep/analytics/configs")
    async def analytics_configs(request: Request) -> JSONResponse:
        require_admin(request)
        search = (request.query_params.get("search") or "").strip()
        order = "f1_mean DESC NULLS LAST"
        params: list[Any] = []
        where = ""
        if search:
            where = "WHERE config_key ILIKE %s"
            params.append(f"%{search}%")
        with db_cursor(EP_DB, None) as (_conn, cur):
            cur.execute(
                f"SELECT * FROM exp_analytics.mv_config_rollup {where} ORDER BY {order}",
                params,
            )
            return JSONResponse({"rows": _rows(cur)})

    @router.get("/api/ep/analytics/curves")
    async def analytics_curves(request: Request) -> JSONResponse:
        require_admin(request)
        raw = (request.query_params.get("config_key") or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="config_key required (comma-separated for overlay)")
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        if not keys:
            raise HTTPException(status_code=400, detail="no valid config_key")
        with db_cursor(EP_DB, None) as (_conn, cur):
            cur.execute(
                """
                SELECT config_key, epoch, n_active_seeds,
                       val_f1_mean, val_f1_std, best_val_f1_mean, loss_mean, loss_std
                FROM exp_analytics.mv_epoch_rollup
                WHERE config_key = ANY(%s)
                ORDER BY config_key, epoch
                """,
                (keys,),
            )
            rows = _rows(cur)
        # group into per-config series for direct Plotly consumption
        series: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            series.setdefault(r["config_key"], []).append(r)
        return JSONResponse({"series": series, "config_keys": keys})

    @router.get("/api/ep/analytics/pareto")
    async def analytics_pareto(request: Request) -> JSONResponse:
        require_admin(request)
        only_front = (request.query_params.get("frontier_only") or "").strip().lower() in ("1", "true", "yes")
        where = "WHERE on_frontier" if only_front else ""
        with db_cursor(EP_DB, None) as (_conn, cur):
            cur.execute(
                f"SELECT config_key, f1_mean, peak_mb_mean, n_seeds, on_frontier "
                f"FROM exp_analytics.mv_pareto {where} ORDER BY peak_mb_mean"
            )
            return JSONResponse({"rows": _rows(cur)})

    @router.get("/api/ep/analytics/run-diff")
    async def analytics_run_diff(request: Request) -> JSONResponse:
        require_admin(request)
        a = (request.query_params.get("a") or "").strip()
        b = (request.query_params.get("b") or "").strip()
        if not a or not b:
            raise HTTPException(status_code=400, detail="both a and b experiment_name required")
        with db_cursor(EP_DB, None) as (_conn, cur):
            cur.execute(
                "SELECT * FROM exp_analytics.mv_run_diff_cache WHERE experiment_name = ANY(%s)",
                ([a, b],),
            )
            rows = {r["experiment_name"]: r for r in _rows(cur)}
        if a not in rows or b not in rows:
            missing = [x for x in (a, b) if x not in rows]
            raise HTTPException(status_code=404, detail=f"run(s) not found: {missing}")
        ra, rb = rows[a], rows[b]
        diff = []
        for field in sorted(set(ra) | set(rb)):
            va, vb = ra.get(field), rb.get(field)
            if va != vb:
                diff.append({"field": field, "a": va, "b": vb})
        return JSONResponse({"a": ra, "b": rb, "diff": diff})

    @router.get("/api/ep/analytics/runs")
    async def analytics_runs(request: Request) -> JSONResponse:
        require_admin(request)
        config_key = (request.query_params.get("config_key") or "").strip()
        status = (request.query_params.get("status") or "").strip()
        try:
            limit = min(int(request.query_params.get("limit") or 200), 1000)
        except ValueError:
            limit = 200
        clauses: list[str] = []
        params: list[Any] = []
        if config_key:
            clauses.append("config_key = %s")
            params.append(config_key)
        if status:
            clauses.append("status = %s")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        with db_cursor(EP_DB, None) as (_conn, cur):
            cur.execute(
                f"""
                SELECT experiment_name, config_key, seed, status,
                       result_f1, result_auc, result_peak_mb, group_id, batch_id
                FROM exp_analytics.mv_run_diff_cache
                {where}
                ORDER BY result_f1 DESC NULLS LAST
                LIMIT %s
                """,
                params,
            )
            return JSONResponse({"rows": _rows(cur)})

    @router.post("/api/ep/analytics/refresh")
    async def analytics_refresh(request: Request) -> JSONResponse:
        require_admin(request)
        refreshed = []
        with db_cursor(EP_DB, None) as (conn, cur):
            for mv in _MVS:
                # CONCURRENTLY needs the unique index each MV ships with.
                cur.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY exp_analytics.{mv}")
                refreshed.append(mv)
            conn.commit()
        return JSONResponse({"refreshed": refreshed})

    return router
