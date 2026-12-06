#!/usr/bin/env python3
"""Raven side of the Weaver standing binding (contract .bh/contracts/weaver-standing-binding-v1.json).

  registry-upsert [--apply]          upsert bh_runtime.standing_job rows from the binding (revision bumps on change)
  env [--apply] [--out P]            render the standing runtime env file (default ~/.config/bh-weaver/standing.env)
  ncs3 <job> [--apply]               3-sample NCS: run Weaver's own nerve probe() against the bound endpoint and
                                     match each sample with the legacy bh-engine observation nearest in time;
                                     as role weaver_standing write one standing_run + one standing_receipt
  draft <job> [--out DIR]            from a PASS ncs3 evidence: an UNSIGNED acceptance draft for subPO-Goose (Raven
                                     never signs Weaver's acceptance) + Raven's legacy cutover receipt; the cutover
                                     itself stays `bh engine handover <legacy> --to weaver --apply` on subPO's receipt

Evidence and receipts: ~/Work/.bh/Weaver/Receipts/bh-job-acceptance/ (override BH_WEAVER_ACCEPTANCE_DIR).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("WORK_ROOT") or HERE.parents[2]).resolve()
BINDING = WORK / ".bh/contracts/weaver-standing-binding-v1.json"
STANDING_ROOT = Path(os.environ.get("BH_WEAVER_STANDING_ROOT")
                     or Path.home() / ".local/state/bh-weaver/subpo-v53/worktree")
INBOX = Path(os.environ.get("BH_WEAVER_ACCEPTANCE_DIR") or "~/Work/.bh/Weaver/Receipts/bh-job-acceptance")
PG_ADMIN = {"host": "~/.local/pgsql-goose18-data", "port": "5435", "user": "arthur0824hao"}


def utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def binding() -> dict:
    return json.loads(BINDING.read_text(encoding="utf-8"))


def psql(sql: str, *, role: str | None = None, vars_: dict | None = None) -> str:
    env = dict(os.environ, PGHOST=PG_ADMIN["host"], PGPORT=PG_ADMIN["port"], PGUSER=role or PG_ADMIN["user"])
    argv = ["psql", "-d", "Work-memory", "-v", "ON_ERROR_STOP=1", "-Atq"]
    for k, v in (vars_ or {}).items():
        argv += ["-v", f"{k}={v}"]
    p = subprocess.run(argv, input=sql, capture_output=True, text=True, env=env, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[-600:])
    return p.stdout.strip()


def handover_mod():
    spec = importlib.util.spec_from_file_location("bh_engine_handover", HERE / "bh_engine_handover.py")
    m = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(m)
    return m


def registry_upsert(apply: bool) -> int:
    b = binding()
    out = []
    for job_id, j in b["jobs"].items():
        h = handover_mod()
        raw = h.raw_jobs(WORK).get(j["legacy_job"]) or {}
        config = {"legacy_job": j["legacy_job"], "legacy_job_sha256": h.job_sha_of(raw) if raw else None,
                  "cutover_owner": j["cutover_owner"], "endpoints": {k: v for k, v in j["endpoints"].items() if k != "note"},
                  "legacy_observation_log": j["legacy_observation_log"], "ncs": j["ncs"],
                  "contract": b["contract"], "binding": "bh/weaver-standing-binding/v1"}
        row = {"job_id": job_id, "owner_seat": j["owner_seat"], "nerve": j["nerve"], "mode": j["mode"],
               "interval_seconds": j["interval_seconds"], "timeout_seconds": j["timeout_seconds"], "config": config}
        if not apply:
            out.append({"state": "DRY-RUN", "row": row})
            continue
        doc = json.dumps(row, sort_keys=True)
        res = psql("""
WITH r AS (SELECT :'doc'::jsonb AS d)
INSERT INTO bh_runtime.standing_job AS s (job_id, owner_seat, nerve, mode, interval_seconds, timeout_seconds, config)
SELECT d->>'job_id', d->>'owner_seat', d->>'nerve', d->>'mode', (d->>'interval_seconds')::int,
       (d->>'timeout_seconds')::int, d->'config' FROM r
ON CONFLICT (job_id) DO UPDATE SET owner_seat = EXCLUDED.owner_seat, nerve = EXCLUDED.nerve, mode = EXCLUDED.mode,
       interval_seconds = EXCLUDED.interval_seconds, timeout_seconds = EXCLUDED.timeout_seconds, config = EXCLUDED.config,
       revision = s.revision + 1, updated_at = now()
 WHERE (s.owner_seat, s.nerve, s.mode, s.interval_seconds, s.timeout_seconds, s.config)
       IS DISTINCT FROM (EXCLUDED.owner_seat, EXCLUDED.nerve, EXCLUDED.mode, EXCLUDED.interval_seconds,
                         EXCLUDED.timeout_seconds, EXCLUDED.config);
SELECT json_build_object('job_id', job_id, 'revision', revision, 'updated_at', updated_at, 'enabled', enabled,
                         'config_sha256', encode(sha256(convert_to(config::text, 'UTF8')), 'hex'))
  FROM bh_runtime.standing_job WHERE job_id = :'job';""", vars_={"doc": doc, "job": job_id})
        out.append({"state": "UPSERTED", "registry": json.loads(res.splitlines()[-1])})
    print(json.dumps({"schema": "bh/standing-registry-upsert-receipt/v1", "at": utc(), "by": "raven", "rows": out},
                     indent=1))
    return 0


def render_env(apply: bool, out: str | None) -> int:
    b = binding()
    lines = ["# Weaver standing runtime binding (Raven-owned source: .bh/contracts/weaver-standing-binding-v1.json).",
             "# Rendered by `weaver-standing-bind.py env --apply`; edit the contract, not this file.",
             f'BH_STANDING_PG_DSN="{b["pg"]["dsn"]}"']
    for j in b["jobs"].values():
        for k, v in j["endpoints"].items():
            if k != "note":
                lines.append(f"{k}={v}")
    text = "\n".join(lines) + "\n"
    path = Path(out) if out else Path.home() / ".config/bh-weaver/standing.env"
    if not apply:
        print(text, end="")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    print(json.dumps({"state": "RENDERED", "path": str(path), "sha256": sha(text.encode())}))
    return 0


def legacy_rows(log: Path) -> list[dict]:
    rows = []
    for p in (log.with_name(log.name + ".1"), log):
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    d = json.loads(line)
                    d["_t"] = datetime.strptime(d["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                    rows.append(d)
                except (ValueError, KeyError, TypeError):
                    continue
        except OSError:
            continue
    return rows


def ncs3(job_id: str, apply: bool) -> int:
    b = binding()
    j = b["jobs"][job_id]
    url = j["endpoints"]["WB_HEALTH_URL"]
    n, interval, window = j["ncs"]["samples"], j["ncs"]["interval_seconds"], j["ncs"]["match_window_seconds"]
    sys.path.insert(0, str(STANDING_ROOT))
    nerve = importlib.import_module("standing_runtime.nerves.wb_health_probe")
    rev = subprocess.run(["git", "-C", str(STANDING_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if not apply:
        print(json.dumps({"state": "DRY-RUN", "would": f"{n} samples of {url} every {interval}s", "standing_rev": rev}))
        return 0
    samples = []
    for i in range(1, n + 1):
        t0 = time.time()
        s = nerve.probe(url, timeout_seconds=j["timeout_seconds"], sample_id=f"standing-{i}").to_dict()
        samples.append({"t": t0, "standing": s})
        if i < n:
            time.sleep(interval)
    time.sleep(35)                          # let the legacy 30 s cadence record the observation after the last sample
    log = Path(j["legacy_observation_log"].replace("$WORK", os.environ.get("BH_ENGINE_WORK") or str(WORK)))
    rows = legacy_rows(log)
    divergences = 0
    for s in samples:
        near = min(rows, key=lambda r: abs(r["_t"] - s["t"]), default=None)
        code = str(s["standing"].get("status_code") or "000")
        if near is None or abs(near["_t"] - s["t"]) > window:
            s["legacy"], s["match"] = None, "NO_LEGACY_OBSERVATION_IN_WINDOW"
            divergences += 1
        else:
            s["legacy"] = {k: near[k] for k in ("ts", "url", "http", "via") if k in near}
            s["delta_sec"] = round(near["_t"] - s["t"], 1)
            s["match"] = "EQUAL" if near.get("http") == code and near.get("url") == url else "DIVERGENT"
            divergences += s["match"] != "EQUAL"
        s["t"] = datetime.fromtimestamp(s["t"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    verdict = "PASS" if divergences == 0 else "FAIL"
    body = {"schema": "bh/standing-ncs3-evidence/v1", "job": job_id, "legacy_job": j["legacy_job"], "url": url,
            "standing_root": str(STANDING_ROOT), "standing_rev": rev, "nerve": j["nerve"] + " (probe)",
            "samples": samples, "divergences": divergences, "verdict": verdict, "at": utc(), "by": "raven"}
    payload = json.dumps(body, sort_keys=True)
    # Prove the PG binding end to end as the standing role itself.
    res = psql("""
WITH run AS (
  INSERT INTO bh_runtime.standing_run (job_id, execution_owner, state, started_at, finished_at, result)
  VALUES (:'job', 'raven-ncs3', :'verdict', (:'p'::jsonb->'samples'->0->>'t')::timestamptz, now(), :'p'::jsonb)
  RETURNING run_id)
INSERT INTO bh_runtime.standing_receipt (run_id, effect_id, writer, state, payload, payload_sha256)
SELECT run_id, 'raven:ncs3:' || :'job', 'Raven', :'verdict', :'p'::jsonb, :'psha' FROM run
RETURNING json_build_object('run_id', run_id, 'receipt_id', receipt_id);""",
               role="weaver_standing", vars_={"job": job_id, "verdict": verdict, "p": payload,
                                              "psha": sha(payload.encode())})
    body["pg"] = json.loads(res.splitlines()[-1])
    INBOX.mkdir(parents=True, exist_ok=True)
    path = INBOX / f"{j['legacy_job']}.ncs3.{body['at'].replace(':', '')}.json"
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"verdict": verdict, "divergences": divergences, "evidence": str(path), "pg": body["pg"]}, indent=1))
    return 0 if verdict == "PASS" else 1


def draft(job_id: str, out: str | None) -> int:
    """Raven never signs Weaver's acceptance (that is subPO-Goose's verdict). From a PASS ncs3 evidence this writes
    (a) an UNSIGNED bh/weaver-job-acceptance/v1 draft -- verdict DRAFT_FOR_SUBPO, accepted_by empty, so it can never
    satisfy `bh engine handover` until subPO writes the real receipt to the inbox -- and (b) Raven's own legacy
    cutover receipt (conditions + commands). Both go to --out (default: the evidence directory, *.draft / *.cutover)."""
    b = binding()
    j = b["jobs"][job_id]
    legacy = j["legacy_job"]
    ev_path = max(INBOX.glob(f"{legacy}.ncs3.*.json"), default=None)
    if ev_path is None:
        print(json.dumps({"state": "REFUSED", "reason": "no ncs3 evidence"}))
        return 1
    ev = json.loads(ev_path.read_text(encoding="utf-8"))
    if ev.get("verdict") != "PASS" or ev.get("divergences") != 0:
        print(json.dumps({"state": "REFUSED", "reason": "latest ncs3 evidence is not PASS", "evidence": str(ev_path)}))
        return 1
    h = handover_mod()
    raw = h.raw_jobs(WORK)[legacy]
    jsha = h.job_sha_of(raw)
    receipt = {
        "schema": h.RECEIPT_SCHEMA, "contract": h.CONTRACT, "job": legacy, "job_sha256": jsha, "executor": "weaver",
        "verdict": "DRAFT_FOR_SUBPO", "accepted_by": "", "accepted_at": "",
        "ncs": {"path": str(ev_path), "sha256": sha(ev_path.read_bytes()), "rc": 0, "verdict": "PASS",
                "predicates": [f"{s['standing']['sample_id']}: standing {s['standing'].get('status_code') or '000'} == "
                               f"legacy {(s.get('legacy') or {}).get('http')} (dt {s.get('delta_sec')} s)"
                               for s in ev["samples"]]},
        "shadow": {"runs": len(ev["samples"]), "divergences": 0, "from": ev["samples"][0]["t"], "to": ev["samples"][-1]["t"]},
        "weaver": {"release": "<subPO: deployed standing release>", "run_id": "<subPO: standing run id>",
                   "origin_sha256": "", "ncs_pg_run_id": ev["pg"]["run_id"], "ncs_pg_receipt_id": ev["pg"]["receipt_id"],
                   "ncs_standing_rev": ev["standing_rev"]},
        "_how_to_sign": "subPO-Goose: set verdict ACCEPTED, accepted_by, accepted_at, weaver.release/run_id from the "
                        f"live standing unit, write to {INBOX}/{legacy}.{jsha[:12]}.json",
    }
    cutover = {
        "schema": "bh/legacy-cutover-receipt/v1", "legacy_job": legacy, "job_sha256": jsha, "standing_job": job_id,
        "owner": "raven", "at": utc(), "state": "ARMED_WAITING_SUBPO_ACCEPTANCE_AND_STANDING_LIVE",
        "ncs3_evidence": {"path": str(ev_path), "sha256": sha(ev_path.read_bytes()), "verdict": "PASS"},
        "cutover_condition": [
            f"subPO-Goose writes the signed bh/weaver-job-acceptance/v1 receipt {legacy}.{jsha[:12]}.json to {INBOX}",
            "bh-weaver-standing@ serve-wb-health active on node-a with ~/.config/bh-weaver/standing.env",
            ">= 3 consecutive bh_runtime.standing_run rows for job wb-health-probe by the standing runtime",
        ],
        "cutover_command": f"bh engine handover {legacy} --to weaver --apply   (Raven; fail-closed on the receipt)",
        "rollback_command": f"bh engine handover {legacy} --to weaver --stage revert --apply",
        "legacy_state_now": "bh-engine executes; weaver-shadow recorded in .bh/config/bh-job-handover.yaml",
    }
    d = Path(out) if out else ev_path.parent
    d.mkdir(parents=True, exist_ok=True)
    rp, cp = d / f"{legacy}.acceptance.draft.json", d / f"{legacy}.cutover.json"
    rp.write_text(json.dumps(receipt, indent=1) + "\n", encoding="utf-8")
    cp.write_text(json.dumps(cutover, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"state": "WRITTEN", "draft": str(rp), "cutover": str(cp),
                      "draft_valid_for_handover": not h.validate_receipt(WORK, legacy, raw, receipt),
                      "predicates": receipt["ncs"]["predicates"]}, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("registry-upsert", "env", "ncs3", "draft"):
        x = sub.add_parser(name)
        x.add_argument("--apply", action="store_true")
        if name in ("ncs3", "draft"):
            x.add_argument("job")
        if name in ("env", "draft"):
            x.add_argument("--out")
    a = p.parse_args(argv)
    if a.cmd == "registry-upsert":
        return registry_upsert(a.apply)
    if a.cmd == "env":
        return render_env(a.apply, a.out)
    if a.cmd == "ncs3":
        return ncs3(a.job, a.apply)
    return draft(a.job, a.out)


if __name__ == "__main__":
    raise SystemExit(main())
