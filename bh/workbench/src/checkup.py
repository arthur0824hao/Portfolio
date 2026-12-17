"""Checkup panel router (Finch 2026-06-15; CheckupTab WPT, Arthur「加一個tab我要看問卷」).

Thin VIEW over .bh/sentinel-log/checkup/<agent>.jsonl — returns recent self-check entries per agent
(the bh.checkup friction questionnaire: concerns / friction / suggestions / risks / focus).
Does NOT re-implement the checkup logic — single source is .bh/scripts/bh-checkup.py + the jsonl ledgers.

Endpoints (server.py include_router; require_login + require_admin injected):
  GET  /api/checkups?limit=N    → {agents:{<agent>:[{ts,answers}...]}, escalations:[...], fields:[...]}
  GET  /api/checkup-cadence     → {default_n_wag, min_interval_sec}  (CheckupCadenceTune ④ WB.WAG 可調)
  POST /api/checkup-cadence     → {ok} — admin-only, validated, targeted text-replace (preserves yaml comments)
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

WORK = Path(os.environ["WORK_ROOT"]) if os.environ.get("WORK_ROOT") else Path(__file__).resolve().parents[5]  # host-agnostic (Arthur finch-434 directive; was stale /share/node-x → upload-500 class)
CHECKUP_DIR = WORK / ".bh/sentinel-log/checkup"
CADENCE_CFG = WORK / ".bh/config/checkup-questionnaire.yaml"
# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[3])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402


def _agents_roster():  # P-Finch-343: canonical roster via the body adapter (no hardcoded literal)
    return tuple(bh_body.agent_names())


AGENTS = _agents_roster()
FIELDS = ["concerns", "friction", "suggestions", "risks", "focus"]
# validation bounds (Arthur 2026-06-15 cadence params: 5turn / 30min-max)
N_WAG_MIN, N_WAG_MAX = 1, 20
INTERVAL_MIN, INTERVAL_MAX = 60, 7200


def _read_jsonl(path: Path, limit: int) -> list:
    rows: list = []
    if not path.exists():
        return rows
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:  # noqa: BLE001
            continue
    return rows


def _read_cadence() -> dict:
    """Read default_n_wag + min_interval_sec from checkup config (text parse, no yaml dep)."""
    out: dict = {"default_n_wag": None, "min_interval_sec": None}
    try:
        txt = CADENCE_CFG.read_text(encoding="utf-8")
    except OSError:
        return out
    for key in out:
        m = re.search(rf"^\s*{key}:\s*(\d+)", txt, re.M)
        if m:
            out[key] = int(m.group(1))
    return out


def _write_cadence(n_wag: int, interval: int) -> dict:
    """Targeted text-replace of the 2 cadence values (preserves comments). Atomic write."""
    try:
        txt = CADENCE_CFG.read_text(encoding="utf-8")
    except OSError as e:  # noqa: BLE001
        return {"ok": False, "error": f"read failed: {e}"}
    new = re.sub(r"(^\s*default_n_wag:\s*)\d+", rf"\g<1>{n_wag}", txt, count=1, flags=re.M)
    if re.search(r"^\s*min_interval_sec:\s*\d+", new, re.M):
        new = re.sub(r"(^\s*min_interval_sec:\s*)\d+", rf"\g<1>{interval}", new, count=1, flags=re.M)
    else:  # insert after default_n_wag line if the key is absent
        new = re.sub(r"(^(\s*)default_n_wag:\s*\d+.*$)",
                     rf"\g<1>\n\g<2>min_interval_sec: {interval}", new, count=1, flags=re.M)
    try:
        tmp = CADENCE_CFG.with_name(CADENCE_CFG.name + ".tmp")
        tmp.write_text(new, encoding="utf-8")
        os.replace(str(tmp), str(CADENCE_CFG))
    except OSError as e:  # noqa: BLE001
        return {"ok": False, "error": f"write failed: {e}"}
    return {"ok": True}


def _load_child_router(
    router: APIRouter,
    *,
    filename: str,
    module_name: str,
    factory_name: str,
    require_login,
    require_admin,
) -> None:
    """Load one isolated Workbench child router without extending server.py coupling."""
    path = Path(__file__).parent / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"{module_name} route loader unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise RuntimeError(f"{module_name} route factory unavailable")
    router.include_router(factory(WORK, require_login, require_admin or require_login))


def _include_speech_observation_router(router: APIRouter, require_login, require_admin) -> None:
    """Register the legacy Speech observation diagnostic route."""
    _load_child_router(
        router,
        filename="speech_observation.py",
        module_name="speech_observation",
        factory_name="create_speech_observation_router",
        require_login=require_login,
        require_admin=require_admin,
    )


def _include_speech_demo_router(router: APIRouter, require_login, require_admin) -> None:
    """Register WB.portal.speechdemo as a separate R1→R5 product route."""
    _load_child_router(
        router,
        filename="speech_demo.py",
        module_name="speech_demo",
        factory_name="create_speech_demo_router",
        require_login=require_login,
        require_admin=require_admin,
    )


def create_checkup_router(require_login, require_admin=None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/checkups")
    def checkups(request: Request):
        require_login(request)
        qp = request.query_params
        try:
            limit = int(qp.get("limit", "10"))
        except ValueError:
            limit = 10
        limit = max(1, min(limit, 100))
        agents = {}
        for a in AGENTS:
            rows = _read_jsonl(CHECKUP_DIR / f"{a}.jsonl", limit)
            if rows:
                agents[a] = list(reversed(rows))  # newest first
        escalations = list(reversed(_read_jsonl(CHECKUP_DIR / "escalation-candidates.jsonl", limit)))
        return {"agents": agents, "escalations": escalations, "fields": FIELDS}

    @router.get("/api/checkup-cadence")
    def checkup_cadence_get(request: Request):
        require_login(request)
        c = _read_cadence()
        c["bounds"] = {"n_wag": [N_WAG_MIN, N_WAG_MAX], "interval_sec": [INTERVAL_MIN, INTERVAL_MAX]}
        return c

    @router.post("/api/checkup-cadence")
    async def checkup_cadence_set(request: Request):
        (require_admin or require_login)(request)  # config-write = admin-only (block ro roles)
        try:
            body = await request.json()
            n_wag = int(body.get("default_n_wag"))
            interval = int(body.get("min_interval_sec"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "default_n_wag + min_interval_sec must be integers"}, status_code=400)
        if not (N_WAG_MIN <= n_wag <= N_WAG_MAX):
            return JSONResponse({"ok": False, "error": f"default_n_wag must be {N_WAG_MIN}-{N_WAG_MAX}"}, status_code=400)
        if not (INTERVAL_MIN <= interval <= INTERVAL_MAX):
            return JSONResponse({"ok": False, "error": f"min_interval_sec must be {INTERVAL_MIN}-{INTERVAL_MAX}"}, status_code=400)
        r = _write_cadence(n_wag, interval)
        return JSONResponse(r, status_code=200 if r.get("ok") else 500)

    _include_speech_observation_router(router, require_login, require_admin)
    _include_speech_demo_router(router, require_login, require_admin)
    return router
