"""bh-engine WB M1 router: sentinel/action bus over the bh_engine schema (Work-memory).

Browser side (session cookie + CSRF):
  GET  /bh-engine                      page (mobile-first)
  GET  /api/bh-engine/machines         sentinel roster + liveness
  GET  /api/bh-engine/actions          recent actions (?machine_id=&limit=)
  GET  /api/bh-engine/actions/{id}
  GET  /api/bh-engine/events           log module: bus events (?machine_id=&kind=&since_id=&limit=)
  POST /api/bh-engine/actions          admin: enqueue {machine_id, verb, args, confirm?:true}
                                        (API_CONTRACT_V2 'Mutating surfaces': verbs in BLAST_RADIUS_VERBS
                                        require args.confirm is True else 428 WB_CONFIRM_REQUIRED, no effect)
  POST /api/bh-engine/machines         admin: register {machine_id, cluster} -> token (shown once)
Sentinel side (Authorization: Bearer <machine token>; middleware exempts this prefix):
  POST /api/bh-engine/sentinel/heartbeat {machine_id, facts, verbs, version}
  POST /api/bh-engine/sentinel/claim     {machine_id, lease_seconds} -> {action|null}
  POST /api/bh-engine/sentinel/result    {machine_id, action_id, ok, result}
  POST /api/bh-engine/sentinel/log       {machine_id, events:[{kind, ref, level, payload}]}
  POST /api/bh-engine/sentinel/prime-inbox-status read-only historical receipt reconciliation
  Legacy prime-inbox enqueue is removed; use the packaged native Thread nerve with explicit
  kind/recipient/sender/request identity, not historical target/type/priority/receipt_id envelopes.

Log module: every state transition is written twice — a row in bh_engine.events (queryable from the
page) and a line in the append-only JSONL journal (~/.local/state/bh/bh-engine/journal/global.jsonl,
schema bh-engine-bus-event/v1, safe telemetry only). See .bh/scripts/bh-engine/bh_engine_journal.py.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import secrets
import subprocess
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

DB = "Work-memory"
VERBS = ("ping", "host-facts", "inbox-write", "send-to-pane", "script.execute", "handoff.run", "handoff.status", "pane.read", "pane.send")
# API_CONTRACT_V2 'Mutating surfaces': verbs with fleet blast radius require confirm:true before this
# router will even queue them (checked at enqueue time, before the machine ever sees the action) — this
# already-shipped v1 path is what pane.send (arbitrary text injected into any live agent's terminal) is
# reachable through today, ahead of the v2 confirm-gated /api/v2/actions milestone landing.
BLAST_RADIUS_VERBS = frozenset({"send-to-pane", "handoff.run", "script.execute", "pane.send"})
ONLINE_SECONDS = 45
SCHEMA_SQL = Path(__file__).resolve().parents[4] / "scripts/bh-engine/bh-engine-wb-check.sql"
_JOURNAL_PY = Path(__file__).resolve().parents[4] / "scripts/bh-engine/bh_engine_journal.py"
WORK_ROOT = Path(__file__).resolve().parents[5]
REGISTRY_REL = ".bh/config/bh-action-issue-capabilities.json"
REGISTRY_REF = "origin/main"   # M3: catalogue = the registry at this ref, not the (stale) checkout
CAP_FIELDS = ("action_class", "commit", "path", "blob", "interpreter", "timeout_seconds", "terminal_phase",
              "effect_boundary", "continuation", "source_ref")


def load_capabilities() -> dict[str, Any]:
    """Registry at REGISTRY_REF (fallback: worktree file). Never raises; source names what was read."""
    source, text = "", ""
    try:
        cp = subprocess.run(["git", "-C", str(WORK_ROOT), "show", f"{REGISTRY_REF}:{REGISTRY_REL}"],
                            capture_output=True, text=True, timeout=20, check=False)
        if cp.returncode == 0:
            sha = subprocess.run(["git", "-C", str(WORK_ROOT), "rev-parse", "--short", REGISTRY_REF],
                                 capture_output=True, text=True, timeout=10, check=False).stdout.strip()
            source, text = f"{REGISTRY_REF}@{sha or '?'}", cp.stdout
    except (OSError, subprocess.SubprocessError):
        pass
    if not text:
        f = WORK_ROOT / REGISTRY_REL
        if f.is_file():
            source, text = "worktree", f.read_text(encoding="utf-8")
    try:
        reg = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"ok": False, "source": source, "error": "REGISTRY_UNPARSEABLE", "capabilities": []}
    caps = []
    for cid, c in sorted((reg.get("capabilities") or {}).items()):
        if not isinstance(c, dict):
            continue
        row = {"id": cid}
        for k in CAP_FIELDS:
            if k in c:
                row[k] = c[k]
        row["pinned"] = len(str(c.get("commit") or "")) == 40 and len(str(c.get("blob") or "")) == 40 and bool(c.get("path"))
        caps.append(row)
    return {"ok": True, "source": source, "schema": reg.get("schema"), "capabilities": caps}

_spec = importlib.util.spec_from_file_location("bh_engine_journal", _JOURNAL_PY)
journal = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(journal)  # type: ignore[union-attr]


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def create_bh_engine_router(db_cursor: Callable[..., Any], require_login: Callable[[Request], None],
                            require_admin: Callable[[Request], None], static_dir: Path) -> APIRouter:
    router = APIRouter()

    def ensure_schema() -> None:
        with db_cursor(DB) as (conn, cur):
            cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))

    def log(cur: Any, kind: str, actor: str, *, machine_id: str | None = None, ref: str | None = None,
            level: str = "info", payload: dict[str, Any] | None = None) -> None:
        """Log module write: DB row (same transaction as the state change) + JSONL journal line."""
        ev = journal.event(kind, actor, machine_id=machine_id, ref=ref, level=level, payload=payload)
        cur.execute("""INSERT INTO bh_engine.events (machine_id, actor, kind, ref, level, payload)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (machine_id, actor, kind, ref, ev["level"], json.dumps(ev["payload"])))
        journal.append(journal.global_path(), ev)

    def bearer_machine(request: Request, body: dict[str, Any]) -> str:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="machine bearer required")
        tok = auth[7:].strip()
        mid = str(body.get("machine_id") or "").strip()
        if not mid or not tok:
            raise HTTPException(status_code=401, detail="machine_id and token required")
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT token_sha256 FROM bh_engine.machines WHERE machine_id=%s", (mid,))
            row = cur.fetchone()
        if not row or not hmac.compare_digest(row["token_sha256"], _sha(tok)):
            raise HTTPException(status_code=403, detail="machine token rejected")
        return mid

    async def body_json(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="json body required")
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="json object required")
        return data

    @router.post("/api/bh-engine/sentinel/agent-route")
    async def agent_route(request: Request):
        """Read-only route query for members; identity comes from the authenticated machine.

        No queue insertion, PG forwarding, or client-supplied source-cluster override.
        Delivery must separately preserve the resolved Prime and existing action authorization.
        """
        import datetime
        import yaml
        data = await body_json(request)
        mid = bearer_machine(request, data)
        target = data.get("target")
        if not isinstance(target, str) or not target or len(target) > 128:
            raise HTTPException(status_code=400, detail="bounded target string required")
        try:
            config = yaml.safe_load((WORK_ROOT / ".bh/config/bh-engine-clusters.yaml").read_text())
            sources = [c for c, v in config["clusters"].items()
                       if mid in v.get("host_aliases", []) or mid in v.get("members", {})
                       or any(a["cluster"] == c and a["host"] == mid
                              for a in config["agent_routing"]["agents"].values())]
            if len(sources) != 1:
                return JSONResponse({"ok": False, "code": "UNKNOWN_SOURCE_CLUSTER"}, status_code=403)
            with db_cursor(DB) as (conn, cur):
                cur.execute("SET LOCAL statement_timeout = '5s'")
                cur.execute("SELECT machine_id, last_seen, facts->'agents' AS agents, "
                            "facts->'agents_error' AS agents_error FROM bh_engine.machines")
                machines = [dict(r) for r in cur.fetchall()]
            for machine in machines:
                if machine.get("last_seen") is not None:
                    machine["last_seen"] = machine["last_seen"].isoformat()
            path = WORK_ROOT / ".bh/scripts/bh-engine/bh_engine_agent_route.py"
            spec = importlib.util.spec_from_file_location("engine_agent_route", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.resolve(target, sources[0], config, machines,
                                  datetime.datetime.now(datetime.timezone.utc), source_machine=mid)
        except Exception:
            return JSONResponse({"ok": False, "code": "ENGINE_RESOLUTION_UNAVAILABLE"}, status_code=503)

    @router.post("/api/bh-engine/sentinel/prime-inbox-status")
    async def prime_inbox_status(request: Request):
        """Read-only reconciliation scoped to the authenticated source Prime's receipt."""
        data = await body_json(request)
        mid = bearer_machine(request, data)
        if set(data) - {"machine_id", "receipt_id"}:
            raise HTTPException(status_code=400, detail="unsupported status field")
        try:
            import yaml
            config = yaml.safe_load((WORK_ROOT / ".bh/config/bh-engine-clusters.yaml").read_text())
            path = WORK_ROOT / ".bh/scripts/bh-engine/bh_engine_prime_inbox.py"
            spec = importlib.util.spec_from_file_location("engine_prime_inbox_status", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            key = module.receipt_identity(config, mid, data.get("receipt_id"))
            with db_cursor(DB) as (conn, cur):
                return module.lookup(cur, mid, key)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except Exception:
            return JSONResponse({"ok": False, "code": "PRIME_INBOX_STATUS_UNKNOWN",
                                 "replay_authorized": False}, status_code=503)

    # ---- page --------------------------------------------------------------------------------
    @router.get("/bh-engine")
    def page(request: Request):
        require_login(request)
        return FileResponse(str(static_dir / "bh-engine.html"), media_type="text/html")

    # ---- browser API -------------------------------------------------------------------------
    @router.get("/api/bh-engine/machines")
    def machines(request: Request):
        require_login(request)
        ensure_schema()
        with db_cursor(DB) as (conn, cur):
            cur.execute("""SELECT machine_id, cluster, created_at, last_seen, sentinel_version, facts, verbs,
                                  EXTRACT(EPOCH FROM (now()-last_seen)) AS age_s
                           FROM bh_engine.machines ORDER BY machine_id""")
            rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            age = r.get("age_s")
            r["age_s"] = None if age is None else int(age)
            r["online"] = age is not None and age < ONLINE_SECONDS
            for k in ("created_at", "last_seen"):
                if r.get(k) is not None:
                    r[k] = r[k].isoformat()
        return {"ok": True, "online_seconds": ONLINE_SECONDS, "machines": rows}

    @router.post("/api/bh-engine/machines")
    async def register(request: Request):
        require_admin(request)
        data = await body_json(request)
        mid = str(data.get("machine_id") or "").strip().lower()
        if not mid or not mid.replace("-", "").replace("_", "").isalnum():
            raise HTTPException(status_code=400, detail="machine_id must be [a-z0-9_-]")
        tok = secrets.token_urlsafe(32)
        ensure_schema()
        with db_cursor(DB) as (conn, cur):
            cur.execute("""INSERT INTO bh_engine.machines (machine_id, token_sha256, cluster)
                           VALUES (%s,%s,%s)
                           ON CONFLICT (machine_id) DO UPDATE SET token_sha256=EXCLUDED.token_sha256,
                                                                  cluster=COALESCE(EXCLUDED.cluster, bh_engine.machines.cluster)""",
                        (mid, _sha(tok), (data.get("cluster") or None)))
            log(cur, "machine.registered", getattr(request.state, "username", "?"), machine_id=mid,
                payload={"cluster": data.get("cluster"), "token_sha256_prefix": _sha(tok)[:12]})
        return {"ok": True, "machine_id": mid, "token": tok,
                "note": "token shown once; store in ~/.config/bh-engine/sentinel.token on that machine"}

    @router.get("/api/bh-engine/actions")
    def actions(request: Request, machine_id: str = "", limit: int = 50):
        require_login(request)
        ensure_schema()
        limit = max(1, min(int(limit), 500))
        with db_cursor(DB) as (conn, cur):
            if machine_id:
                cur.execute("SELECT * FROM bh_engine.actions WHERE machine_id=%s ORDER BY id DESC LIMIT %s", (machine_id, limit))
            else:
                cur.execute("SELECT * FROM bh_engine.actions ORDER BY id DESC LIMIT %s", (limit,))
            rows = [_row(dict(r)) for r in cur.fetchall()]
        return {"ok": True, "actions": rows}

    @router.get("/api/bh-engine/actions/{action_id}")
    def action_one(request: Request, action_id: int):
        require_login(request)
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT * FROM bh_engine.actions WHERE id=%s", (action_id,))
            row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="action not found")
        return {"ok": True, "action": _row(dict(row))}

    @router.get("/api/bh-engine/capabilities")
    def capabilities(request: Request):
        require_login(request)
        out = load_capabilities()
        ensure_schema()
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT machine_id, verbs, EXTRACT(EPOCH FROM (now()-last_seen)) AS age_s FROM bh_engine.machines")
            out["executors"] = sorted(r["machine_id"] for r in cur.fetchall()
                                      if isinstance(r["verbs"], list) and "script.execute" in r["verbs"]
                                      and r["age_s"] is not None and float(r["age_s"]) < ONLINE_SECONDS)
        return out

    @router.get("/api/bh-engine/handoffs")
    def handoffs(request: Request):
        """Per-machine handoff sensor summaries as reported in host-facts (source: bh handoff durable roots)."""
        require_login(request)
        ensure_schema()
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT machine_id, facts, EXTRACT(EPOCH FROM (now()-last_seen)) AS age_s FROM bh_engine.machines ORDER BY machine_id")
            rows = [dict(r) for r in cur.fetchall()]
        out = []
        for r in rows:
            f = r.get("facts") or {}
            out.append({"machine_id": r["machine_id"], "online": r["age_s"] is not None and float(r["age_s"]) < ONLINE_SECONDS,
                        "handoffs": f.get("handoffs") or {}, "handoff_runtime": f.get("handoff_runtime") or {}})
        return {"ok": True, "machines": out}

    @router.get("/api/bh-engine/events")
    def events(request: Request, machine_id: str = "", kind: str = "", since_id: int = 0, limit: int = 80):
        """Log module read side. Newest first; `since_id` for incremental polling (returns id > since_id)."""
        require_login(request)
        ensure_schema()
        limit = max(1, min(int(limit), 1000))
        where, params = [], []
        if machine_id:
            where.append("machine_id=%s"); params.append(machine_id)
        if kind:
            where.append("kind LIKE %s"); params.append(kind + "%")
        if since_id:
            where.append("id > %s"); params.append(int(since_id))
        sql = "SELECT id, ts, machine_id, actor, kind, ref, level, payload FROM bh_engine.events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT %s"; params.append(limit)
        with db_cursor(DB) as (conn, cur):
            cur.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            r["ts"] = r["ts"].isoformat()
        return {"ok": True, "events": rows, "journal": str(journal.global_path())}

    @router.post("/api/bh-engine/actions")
    async def enqueue(request: Request):
        require_admin(request)
        data = await body_json(request)
        mid = str(data.get("machine_id") or "").strip()
        verb = str(data.get("verb") or "").strip()
        args = data.get("args") or {}
        if verb not in VERBS:
            raise HTTPException(status_code=400, detail=f"verb must be one of {list(VERBS)}")
        if not isinstance(args, dict):
            raise HTTPException(status_code=400, detail="args must be an object")
        if verb in BLAST_RADIUS_VERBS and args.get("confirm") is not True:
            # No DB touch, no effect: refused before the machine/offered-verbs lookup even runs.
            raise HTTPException(status_code=428,
                                detail=f"WB_CONFIRM_REQUIRED:{verb} has fleet blast radius and requires confirm:true")
        ensure_schema()
        who = getattr(request.state, "username", "?")
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT verbs FROM bh_engine.machines WHERE machine_id=%s", (mid,))
            mrow = cur.fetchone()
            if not mrow:
                log(cur, "action.enqueued", who, machine_id=mid, level="warn",
                    payload={"verb": verb, "refused": "machine not registered"})
                raise HTTPException(status_code=404, detail=f"machine not registered: {mid}")
            offered = mrow.get("verbs") if isinstance(mrow.get("verbs"), list) else []
            # ★fail-closed (Merlin PR#2035 review P1): a machine that has never advertised verbs (no heartbeat
            #   yet, or an empty list) accepts NOTHING — the old `if offered and …` let verbs=[] queue anything.
            if verb not in offered:
                log(cur, "action.enqueued", who, machine_id=mid, level="warn",
                    payload={"verb": verb, "refused": "VERB_NOT_OFFERED_BY_MACHINE" if offered else "MACHINE_VERBS_UNKNOWN", "offered": offered})
                raise HTTPException(status_code=409, detail=(f"VERB_NOT_OFFERED_BY_MACHINE:{verb} (offered: {offered})" if offered
                                                             else f"MACHINE_VERBS_UNKNOWN:{mid} has not advertised any verb yet"))
            cur.execute("""INSERT INTO bh_engine.actions (machine_id, verb, args, requested_by, request_origin)
                           VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                        (mid, verb, json.dumps(args), who, (request.headers.get("user-agent") or "")[:200]))
            new_id = cur.fetchone()["id"]
            log(cur, "action.enqueued", who, machine_id=mid, ref=f"action:{new_id}",
                payload={"verb": verb, "args_digest": journal.digest(args), "args_keys": sorted(args.keys())})
        return {"ok": True, "id": new_id, "state": "queued"}

    # ---- sentinel API (bearer) ---------------------------------------------------------------
    @router.post("/api/bh-engine/sentinel/heartbeat")
    async def heartbeat(request: Request):
        data = await body_json(request)
        mid = bearer_machine(request, data)
        facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
        verbs = data.get("verbs") if isinstance(data.get("verbs"), list) else []
        with db_cursor(DB) as (conn, cur):
            cur.execute("SELECT EXTRACT(EPOCH FROM (now()-last_seen)) AS age_s FROM bh_engine.machines WHERE machine_id=%s", (mid,))
            prev = cur.fetchone()
            was_offline = prev is None or prev["age_s"] is None or float(prev["age_s"]) >= ONLINE_SECONDS
            cur.execute("""UPDATE bh_engine.machines SET last_seen=now(), sentinel_version=%s, facts=%s, verbs=%s
                           WHERE machine_id=%s""",
                        (str(data.get("version") or "")[:80], json.dumps(facts), json.dumps(verbs), mid))
            if was_offline:
                log(cur, "sentinel.online", mid, machine_id=mid,
                    payload={"version": str(data.get("version") or "")[:80], "work_head": facts.get("work_head"),
                             "offline_for_s": None if prev is None or prev["age_s"] is None else int(float(prev["age_s"]))})
            # leases that ran out without a result are terminal-typed, never silently requeued
            cur.execute("""UPDATE bh_engine.actions SET state='expired', finished_at=now(),
                                  result=COALESCE(result,'{}'::jsonb) || '{"error":"LEASE_EXPIRED_NO_RESULT"}'::jsonb
                           WHERE machine_id=%s AND state='claimed' AND lease_until < now() RETURNING id, verb""", (mid,))
            for r in cur.fetchall():
                log(cur, "action.expired", "router", machine_id=mid, ref=f"action:{r['id']}", level="warn",
                    payload={"verb": r["verb"], "error": "LEASE_EXPIRED_NO_RESULT"})
        return {"ok": True, "machine_id": mid}

    @router.post("/api/bh-engine/sentinel/claim")
    async def claim(request: Request):
        data = await body_json(request)
        mid = bearer_machine(request, data)
        lease = max(30, min(int(data.get("lease_seconds") or 900), 7200))
        with db_cursor(DB) as (conn, cur):
            cur.execute("""UPDATE bh_engine.actions SET state='claimed', claimed_at=now(),
                                  lease_until=now() + (%s || ' seconds')::interval
                           WHERE id = (SELECT id FROM bh_engine.actions WHERE machine_id=%s AND state='queued'
                                       ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
                           RETURNING id, verb, args""", (str(lease), mid))
            row = cur.fetchone()
            if row:
                log(cur, "action.claimed", mid, machine_id=mid, ref=f"action:{row['id']}",
                    payload={"verb": row["verb"], "lease_s": lease})
        return {"ok": True, "action": (dict(row) if row else None)}

    @router.post("/api/bh-engine/sentinel/result")
    async def result(request: Request):
        data = await body_json(request)
        mid = bearer_machine(request, data)
        try:
            aid = int(data.get("action_id"))
        except Exception:
            raise HTTPException(status_code=400, detail="action_id required")
        res = data.get("result") if isinstance(data.get("result"), dict) else {"value": data.get("result")}
        state = "done" if data.get("ok") else "failed"
        with db_cursor(DB) as (conn, cur):
            cur.execute("""UPDATE bh_engine.actions SET state=%s, finished_at=now(), result=%s
                           WHERE id=%s AND machine_id=%s AND state='claimed' AND lease_until >= now()
                           RETURNING id, verb""",
                        (state, json.dumps(res)[:200000], aid, mid))
            row = cur.fetchone()
            if row:
                log(cur, "action." + state, mid, machine_id=mid, ref=f"action:{aid}",
                    level="info" if state == "done" else "warn",
                    payload={"verb": row["verb"], "rc": res.get("rc"), "elapsed_s": res.get("elapsed_s"),
                             "error": res.get("error"), "result_digest": journal.digest(res)})
        if not row:
            return JSONResponse({"ok": False, "detail": "no claimed action with that id for this machine"}, status_code=409)
        return {"ok": True, "id": aid, "state": state}

    @router.post("/api/bh-engine/sentinel/log")
    async def sentinel_log(request: Request):
        """Sentinels relay their local journal lines (verb.start/verb.end/transport.*) into the shared log."""
        data = await body_json(request)
        mid = bearer_machine(request, data)
        evs = data.get("events") if isinstance(data.get("events"), list) else []
        accepted = 0
        with db_cursor(DB) as (conn, cur):
            for e in evs[:200]:
                if not isinstance(e, dict):
                    continue
                kind = str(e.get("kind") or "")[:64]
                if not kind:
                    continue
                log(cur, kind, mid, machine_id=mid, ref=(str(e.get("ref"))[:120] if e.get("ref") else None),
                    level=str(e.get("level") or "info"), payload=e.get("payload") if isinstance(e.get("payload"), dict) else {})
                accepted += 1
        return {"ok": True, "accepted": accepted}

    return router


def _row(r: dict[str, Any]) -> dict[str, Any]:
    for k in ("created_at", "claimed_at", "lease_until", "finished_at"):
        if r.get(k) is not None:
            r[k] = r[k].isoformat()
    return r
