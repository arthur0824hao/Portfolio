#!/usr/bin/env python3
"""bh ep-where — point-of-use EP DB / current-runtime pointer (P-Aster-24 Q1=A, mem34177).

Answers "where is the EP DB right now?" in ONE command so agents stop port-scanning /
cross-machine (node-x/node-x) archaeology (the MLED search pathology: 7 dead-port probes because
there was no point-of-use current_runtime pointer, only a stale node-x:15435 tunnel line in the
structure-book). Resolves the CANONICAL dsn the EP runtime actually uses
(ep.engine.db_registry._get_dsn), live-probes it (inet_server_addr/port + a real row count), and
prints the singleton declaration + the remote-worker reverse-tunnel topology from machines.json.

Usage:  bh ep-where [--json]
Exit:   0 = EP DB live, 1 = not reachable (still prints what it tried).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
EP_ROOT = WORK_ROOT / "Project" / "ExperimentPipeline"
sys.path.insert(0, str(EP_ROOT))
sys.path.insert(0, str(WORK_ROOT / ".bh" / "scripts" / "lib"))

SINGLETON_DECL = (
    "The EP DB is a singleton on the shared primary/control route resolved by "
    "workmem_pg.resolve_db. The resolved DSN and live probe above are the point-of-use pointer; "
    "generic PG* belongs to the seat's Work-memory route, while explicit EXP_PG* takes precedence. "
    "Remote workers reach the same primary through their configured db_tunnel_port "
    "(see remote_worker_tunnels). An endpoint alone is not server identity. "
    "Use this command, not port-scanning or historical incident addresses, to resolve the current DB."
)


def _redact(dsn: str) -> str:
    return re.sub(r"(password=)\S+", r"\1***", dsn or "")


def _tunnel_topology() -> dict:
    mj = EP_ROOT / "configs" / "machines.json"
    out: dict = {}
    try:
        data = json.loads(mj.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"error": f"machines.json unreadable: {exc}"}

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, dict) and ("db_tunnel_port" in v or "roles" in v):
                    out[str(k)] = {
                        "db_tunnel_port": v.get("db_tunnel_port"),
                        "roles": v.get("roles"),
                        "host": v.get("host"),
                    }
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    return out


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    info: dict = {"nerve": "ep-where", "purpose": "canonical EP DB / current-runtime pointer"}
    try:
        from workmem_pg import resolve_db
        route = resolve_db(os.environ.get("EXP_PGDATABASE", "").strip() or "ExperimentPipeline-database")
        for key in ("host", "port", "user"):
            os.environ["PG" + key.upper()] = str(route[key])
        info["route_source"] = "workmem_pg.resolve_db"
        from ep.engine.db_registry import _get_dsn, get_conn  # noqa: E402
    except Exception as exc:
        info["live"] = False
        info["error"] = f"cannot import ep.engine.db_registry: {exc}"
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 1

    info["resolved_dsn_source"] = "ep.engine.db_registry._get_dsn"
    try:
        info["dsn"] = _redact(_get_dsn())
    except Exception as exc:
        info["dsn_error"] = str(exc)

    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT inet_server_addr()::text, inet_server_port(), current_database(), "
                    "(SELECT count(*) FROM exp_registry.experiments)"
                )
                host, port, db, n = cur.fetchone()
        info["live"] = True
        info["host"] = host or "unix-socket(local)"
        info["port"] = port
        info["database"] = db
        info["experiments_rowcount"] = n
    except Exception as exc:
        info["live"] = False
        info["probe_error"] = str(exc)

    info["remote_worker_tunnels"] = _tunnel_topology()
    info["singleton_declaration"] = SINGLETON_DECL

    if as_json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
    else:
        live = "LIVE" if info.get("live") else "NOT-REACHABLE"
        print(f"EP DB [{live}] host={info.get('host')} port={info.get('port')} "
              f"db={info.get('database')} rows={info.get('experiments_rowcount')}")
        print(f"dsn: {info.get('dsn')}")
        print(SINGLETON_DECL)
        tun = info.get("remote_worker_tunnels") or {}
        for node, t in tun.items():
            if t.get("db_tunnel_port"):
                print(f"  tunnel: {node} localhost:{t['db_tunnel_port']} roles={t.get('roles')}")
    return 0 if info.get("live") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
