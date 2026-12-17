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
  POST /api/bh-engine/sentinel/handoff-relay
       narrow machine-authenticated handoff.run/status transport for claim-v3 pre-effect failover.

Log module: every state transition is written twice — a row in bh_engine.events (queryable from the
page) and a line in the append-only JSONL journal (~/.local/state/bh/bh-engine/journal/global.jsonl,
schema bh-engine-bus-event/v1, safe telemetry only). See .bh/scripts/bh-engine/bh_engine_journal.py.
"""
from __future__ import annotations
import os

import hashlib
import hmac
import importlib.util
import json
import re
import secrets
import subprocess
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

DB = "Work-memory"
VERBS = ("ping", "host-facts", "send-to-pane", "script.execute", "handoff.run", "handoff.status", "pane.read", "pane.send")
BLAST_RADIUS_VERBS = frozenset({"send-to-pane", "handoff.run", "script.execute", "pane.send"})
ONLINE_SECONDS = 45
SCHEMA_SQL = Path(__file__).resolve().parents[4] / "scripts/bh-engine/bh-engine-wb-check.sql"
# Data root: the env WORK_ROOT when the code runs from a separate checkout (WB_CODE_ROOT), else the repo root.
WORK_ROOT = Path(os.environ.get("WORK_ROOT") or Path(__file__).resolve().parents[5]).resolve()
REGISTRY_REL = ".bh/config/bh-action-issue-capabilities.json"
REGISTRY_REF = "origin/main"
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

# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[3])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402
journal = bh_body.body_module_file("bh_engine_journal")


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def _bounded_atom(value: Any, field: str, limit: int = 240) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit or any(ch.isspace() for ch in text):
        raise HTTPException(status_code=400, detail=f"HANDOFF_RELAY_{field.upper()}_GATE")
    return text


def _handoff_descriptor(ref_id: str) -> dict[str, Any]:
    if ":" not in ref_id:
        raise HTTPException(status_code=400, detail="HANDOFF_RELAY_REF_GATE")
    ref, handoff_id = ref_id.split(":", 1)
    if not ref.startswith("Work#") or not handoff_id or "/" in handoff_id or ".." in handoff_id:
        raise HTTPException(status_code=400, detail="HANDOFF_RELAY_REF_GATE")
    path = f".bh/handoffs/{handoff_id}.json"
    for revision in (REGISTRY_REF, "HEAD"):
        try:
            cp = subprocess.run(["git", "-C", str(WORK_ROOT), "show", f"{revision}:{path}"],
                                capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if cp.returncode != 0 or not cp.stdout:
            continue
        try:
            value = json.loads(cp.stdout)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue
        if value.get("ref") != ref or value.get("handoff_id") != handoff_id or value.get("no_replay") is not True:
            continue
        execution = value.get("execution") if isinstance(value.get("execution"), dict) else {}
        if not execution.get("host") or not value.get("effect_id") or not value.get("result_pointer"):
            raise HTTPException(status_code=409, detail="HANDOFF_RELAY_DESCRIPTOR_LINEAGE_GATE")
        return value
    raise HTTPException(status_code=404, detail="HANDOFF_RELAY_DESCRIPTOR_NOT_FOUND")


def create_bh_engine_router(db_cursor: Callable[..., Any], require_login: Callable[[Request], None],
                            require_admin: Callable[[Request], None], static_dir: Path) -> APIRouter:
    router = APIRouter()

    def ensure_schema() -> None:
        with db_cursor(DB) as (conn, cur):
            cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))

    def log(cur: Any, kind: str, actor: str, *, machine_id: str | None = None, ref: str | None = None,
            level: str = "info", payload: dict[str, Any] | None = None) -> None:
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

    def relay_binding(data: dict[str, Any]) -> tuple[dict[str, Any], str]:
        ref_id = _bounded_atom(data.get("ref_id"), "ref")
        descriptor = _handoff_descriptor(ref_id)
        effect_id = _bounded_atom(data.get("effect_id"), "effect_id")
        handoff_id = _bounded_atom(data.get("handoff_id"), "handoff_id")
        result_pointer = _bounded_atom(data.get("result_pointer"), "result_pointer")
        target = _bounded_atom(data.get("target_machine"), "target_machine", 120)
        execution = descriptor.get("execution") if isinstance(descriptor.get("execution"), dict) else {}
        if (descriptor.get("effect_id") != effect_id or descriptor.get("handoff_id") != handoff_id
                or descriptor.get("result_pointer") != result_pointer or str(execution.get("host") or "") != target):
            raise HTTPException(status_code=409, detail="HANDOFF_RELAY_DESCRIPTOR_LINEAGE_GATE")
        return descriptor, target

    def relay_target(target: str, verb: str) -> str:
        with db_cursor(DB) as (conn, cur):
            cur.execute("""SELECT machine_id, verbs, EXTRACT(EPOCH FROM (now()-last_seen)) AS age_s
                           FROM bh_engine.machines
                           WHERE machine_id=%s OR facts->>'hostname'=%s
                           ORDER BY CASE WHEN machine_id=%s THEN 0 ELSE 1 END LIMIT 1""",
                        (target, target, target))
            row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="HANDOFF_RELAY_TARGET_NOT_ENROLLED")
        age = row.get("age_s")
        if age is None or float(age) >= ONLINE_SECONDS:
            raise HTTPException(status_code=409, detail="HANDOFF_RELAY_TARGET_OFFLINE")
        offered = row.get("verbs") if isinstance(row.get("verbs"), list) else []
        if verb not in offered:
            raise HTTPException(status_code=409, detail=f"HANDOFF_RELAY_VERB_NOT_OFFERED:{verb}")
        return str(row["machine_id"])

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
    @router.post("/api/bh-engine/sentinel/handoff-relay")
    async def handoff_relay(request: Request):
        """Narrow relay used only by global-claim v3 after an affirmative pre-effect SSH failure.

        `run` is exact-once per (effect, claim, attempt); `status` is read-only and may refresh. This
        endpoint cannot enqueue any other verb and never accepts source/argv/shell material.
        """
        data = await body_json(request)
        source_mid = bearer_machine(request, data)
        operation = str(data.get("operation") or "").strip()
        if operation not in {"run", "status"}:
            raise HTTPException(status_code=400, detail="HANDOFF_RELAY_OPERATION_GATE")
        descriptor, target = relay_binding(data)
        verb = "handoff.run" if operation == "run" else "handoff.status"
        target_mid = relay_target(target, verb)
        effect_id = str(descriptor["effect_id"])
        handoff_id = str(descriptor["handoff_id"])
        result_pointer = str(descriptor["result_pointer"])
        ref_id = str(data["ref_id"])
        ensure_schema()

        if operation == "run":
            if data.get("confirm") is not True:
                raise HTTPException(status_code=428, detail="WB_CONFIRM_REQUIRED:handoff.run")
            claim_id = _bounded_atom(data.get("claim_id"), "claim_id", 120)
            attempt_id = _bounded_atom(data.get("attempt_id"), "attempt_id", 120)
            with db_cursor(DB) as (conn, cur):
                cur.execute("""INSERT INTO bh_engine.handoff_relays
                               (effect_id,claim_id,attempt_id,handoff_id,result_pointer,source_machine,target_machine)
                               VALUES (%s,%s,%s,%s,%s,%s,%s)
                               ON CONFLICT (effect_id,claim_id,attempt_id) DO NOTHING
                               RETURNING effect_id""",
                            (effect_id, claim_id, attempt_id, handoff_id, result_pointer, source_mid, target_mid))
                inserted = cur.fetchone()
                if inserted:
                    args = {"ref_id": ref_id, "confirm": True}
                    cur.execute("""INSERT INTO bh_engine.actions (machine_id,verb,args,requested_by,request_origin)
                                   VALUES (%s,'handoff.run',%s,%s,'handoff-relay-v3') RETURNING id""",
                                (target_mid, json.dumps(args), f"relay:{source_mid}"))
                    aid = cur.fetchone()["id"]
                    cur.execute("""UPDATE bh_engine.handoff_relays SET action_id=%s
                                   WHERE effect_id=%s AND claim_id=%s AND attempt_id=%s""",
                                (aid, effect_id, claim_id, attempt_id))
                    log(cur, "handoff.relay.enqueued", source_mid, machine_id=target_mid, ref=f"action:{aid}",
                        payload={"effect_id": effect_id, "handoff_id": handoff_id,
                                 "source_machine": source_mid, "target_machine": target_mid})
                else:
                    cur.execute("""SELECT action_id,handoff_id,result_pointer,source_machine,target_machine
                                   FROM bh_engine.handoff_relays
                                   WHERE effect_id=%s AND claim_id=%s AND attempt_id=%s""",
                                (effect_id, claim_id, attempt_id))
                    existing = cur.fetchone()
                    if (not existing or existing["handoff_id"] != handoff_id or existing["result_pointer"] != result_pointer
                            or existing["source_machine"] != source_mid or existing["target_machine"] != target_mid):
                        raise HTTPException(status_code=409, detail="HANDOFF_RELAY_DEDUPE_LINEAGE_COLLISION")
                    aid = existing["action_id"]
                cur.execute("SELECT id,state,result,created_at,claimed_at,finished_at FROM bh_engine.actions WHERE id=%s", (aid,))
                row = cur.fetchone()
            return {"ok": True, "operation": "run", "deduped": inserted is None,
                    "action": (_row(dict(row)) if row else {"id": aid, "state": "queued"})}

        # Read-only target status. Keep at most one in-flight status probe for this source/effect.
        origin = f"handoff-relay-status-v3:{source_mid}:{effect_id}"
        with db_cursor(DB) as (conn, cur):
            cur.execute("""SELECT id,state,result,created_at,claimed_at,finished_at
                           FROM bh_engine.actions WHERE request_origin=%s ORDER BY id DESC LIMIT 1""", (origin,))
            previous = cur.fetchone()
            next_id = None
            if previous is None or previous["state"] in {"done", "failed", "expired"}:
                cur.execute("""INSERT INTO bh_engine.actions (machine_id,verb,args,requested_by,request_origin)
                               VALUES (%s,'handoff.status',%s,%s,%s) RETURNING id""",
                            (target_mid, json.dumps({"ref_id": ref_id}), f"relay:{source_mid}", origin))
                next_id = cur.fetchone()["id"]
                log(cur, "handoff.relay.status", source_mid, machine_id=target_mid, ref=f"action:{next_id}",
                    payload={"effect_id": effect_id, "handoff_id": handoff_id})
            if previous is None:
                cur.execute("SELECT id,state,result,created_at,claimed_at,finished_at FROM bh_engine.actions WHERE id=%s", (next_id,))
                previous = cur.fetchone()
        return {"ok": True, "operation": "status", "next_action_id": next_id,
                "action": (_row(dict(previous)) if previous else None)}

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
        aid, state, res, encoded = _result_submission(data)
        with db_cursor(DB) as (conn, cur):
            cur.execute("""UPDATE bh_engine.actions SET state=%s, finished_at=now(), result=%s
                           WHERE id=%s AND machine_id=%s AND state='claimed' AND lease_until >= now()
                           RETURNING id, verb""",
                        (state, encoded, aid, mid))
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



def _result_submission(data):
    value = data.get("action_id")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise HTTPException(status_code=400, detail="action_id must be a positive signed 64-bit integer")
    if type(data.get("ok")) is not bool:
        raise HTTPException(status_code=400, detail="ok must be a boolean")
    result = data.get("result")
    if not isinstance(result, dict):
        result = {"value": result}
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(status_code=400, detail="result must be valid UTF-8 JSON") from exc
    if size > 200000:
        raise HTTPException(status_code=413, detail="result exceeds the 200000 byte limit")
    # JSON distinguishes a NUL escape from the literal text backslash-u0000.
    # PostgreSQL jsonb rejects the former.
    if any(len(match[1]) % 2 for match in re.finditer(r"(\\+)u0000", encoded)):
        raise HTTPException(status_code=400, detail="result must not contain a NUL character")
    return value, "done" if data["ok"] else "failed", result, encoded

def _row(r: dict[str, Any]) -> dict[str, Any]:
    for k in ("created_at", "claimed_at", "lease_until", "finished_at"):
        if r.get(k) is not None:
            r[k] = r[k].isoformat()
    return r
