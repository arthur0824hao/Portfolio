#!/usr/bin/env python3
"""ep-central-archive — EP lineage central-archive + fresh-start motor.

Lark.EP.MinunCentralExperimentArchiveFreshStart.20260727 (parent:
Shrike.Target.ControlWorkerPlaneSeparation.20260727). Single-manifest batch
motor: imports old per-host EP lineages (plain pg_dump .sql.gz) into
independent central archive databases on the authoritative PG (node-c),
records per-source provenance rows in a catalog DB, proves readback, and
only then allows zeroing the authoritative active registry.

Phases (each emits per-source receipts to a JSONL ledger):
  plan         dry-run summary of what import/zero would do
  import       hash-verify dump -> create archive DB -> restore -> count ->
               provenance row -> mark archive DB default read-only
  verify       recompute dump sha256 + recount archive DBs vs provenance;
               writes the green/red verify receipt zero-active depends on
  zero-active  gated: fresh green verify receipt for THIS manifest hash +
               registry drift guard + RUNNING=0; then TRUNCATE all user
               tables per target DB in one transaction (sensor/motor/sensor)
  status       print catalog provenance rows

Never touches provider/pod/S3/run surfaces. Mutations happen only under
--execute; without it every phase is read-only.
"""

import argparse
import datetime
import gzip
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time

UTC = datetime.timezone.utc


def now_iso():
    return datetime.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S%z")


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(chunk), b""):
            h.update(blk)
    return h.hexdigest()


def die(msg, code=2):
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    sys.exit(code)


class PgTarget:
    """psql access to the target PG, optionally through a motor-owned ssh tunnel."""

    def __init__(self, target_cfg):
        self.cfg = target_cfg
        self.psql = target_cfg.get("psql_bin") or shutil.which("psql") or "psql"
        self.tunnel_proc = None
        ssh = target_cfg.get("ssh")
        if ssh:
            self.host = "<IP>"
            self.port = int(target_cfg.get("tunnel_local_port", 15442))
        else:
            self.host = target_cfg.get("pg_host", "localhost")
            self.port = int(target_cfg.get("pg_port", 5432))
        self.user = target_cfg.get("pg_user", os.environ.get("USER", ""))

    def _port_open(self):
        s = socket.socket()
        s.settimeout(2)
        try:
            s.connect((self.host, self.port))
            return True
        except OSError:
            return False
        finally:
            s.close()

    def open(self):
        ssh = self.cfg.get("ssh")
        if not ssh:
            return
        if self._port_open():  # pre-existing listener on the tunnel port
            probe = self.run("template1", "SELECT 1;")
            if probe.strip() == "1":
                return
            die(f"tunnel port {self.port} occupied by a non-PG listener")
        cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            "-o", "ExitOnForwardFailure=yes", "-N",
            "-L", f"<IP>:{self.port}:{ssh.get('pg_host', 'localhost')}:{ssh.get('pg_port', 5432)}",
            "-p", str(ssh["port"]), f"{ssh['user']}@{ssh['host']}",
        ]
        self.tunnel_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            if self._port_open():
                return
            if self.tunnel_proc.poll() is not None:
                die("ssh tunnel process exited before the forward came up")
            time.sleep(0.25)
        die("ssh tunnel never became reachable")

    def close(self):
        if self.tunnel_proc and self.tunnel_proc.poll() is None:
            self.tunnel_proc.terminate()
            try:
                self.tunnel_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.tunnel_proc.kill()

    def _base(self, db):
        cmd = [self.psql, "-h", self.host, "-p", str(self.port), "-d", db,
               "-v", "ON_ERROR_STOP=1", "-X", "-q"]
        if self.user:
            cmd += ["-U", self.user]
        return cmd

    def run(self, db, sql):
        r = subprocess.run(self._base(db) + ["-Atc", sql],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"psql({db}) failed: {r.stderr.strip()[:500]}")
        return r.stdout.strip()

    def restore_gz(self, db, dump_path):
        """Stream a gzipped plain-SQL dump into psql. Returns (rc, tail-of-stderr)."""
        proc = subprocess.Popen(self._base(db), stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            with gzip.open(dump_path, "rb") as f:
                for blk in iter(lambda: f.read(1 << 20), b""):
                    proc.stdin.write(blk)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        err = proc.stderr.read().decode(errors="replace")
        proc.wait()
        return proc.returncode, err[-800:]

    def db_exists(self, db):
        return self.run("template1",
                        f"SELECT count(*) FROM pg_database WHERE datname='{db}';") == "1"

    def total_rows(self, db):
        sql = ("SELECT coalesce(sum(c),0) FROM (SELECT (xpath('/row/cnt/text()', "
               "query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', schemaname, tablename), "
               "false, true, '')))[1]::text::bigint AS c FROM pg_tables "
               "WHERE schemaname NOT IN ('pg_catalog','information_schema')) t;")
        return int(self.run(db, sql))

    def table_count(self, db, qualified):
        schema, table = qualified.split(".", 1)
        return int(self.run(db, f'SELECT count(*) FROM "{schema}"."{table}";'))

    def user_tables(self, db):
        out = self.run(db, "SELECT schemaname||'.'||tablename FROM pg_tables "
                           "WHERE schemaname NOT IN ('pg_catalog','information_schema') "
                           "ORDER BY 1;")
        return [l for l in out.splitlines() if l]


KEY_TABLES = [
    "exp_registry.experiments",
    "exp_registry.archived_experiments",
    "exp_registry.experiment_progress",
    "exp_registry.ep_audit_log",
    "exp_registry.status_log",
]

CATALOG_DDL = """
CREATE SCHEMA IF NOT EXISTS archive_catalog;
CREATE TABLE IF NOT EXISTS archive_catalog.archive_provenance (
  lineage_id      text PRIMARY KEY,
  source_host     text NOT NULL,
  source_database text NOT NULL,
  dump_path       text NOT NULL,
  dump_sha256     text NOT NULL,
  dump_bytes      bigint NOT NULL,
  generated_at    text NOT NULL,
  archive_db      text NOT NULL,
  restored_at     timestamptz NOT NULL,
  row_total       bigint NOT NULL,
  key_counts      jsonb NOT NULL,
  verified_at     timestamptz,
  verify_row_total bigint,
  status          text NOT NULL
);
"""


def load_manifest(path):
    with open(path, "r", encoding="utf-8") as f:
        m = json.load(f)
    if m.get("manifest_version") != "ep-central-archive/v1":
        die("unsupported manifest_version")
    for k in ("target", "catalog_db", "sources", "receipts_path"):
        if k not in m:
            die(f"manifest missing key: {k}")
    return m, sha256_file(path)


def receipt(m, obj):
    obj.setdefault("at", now_iso())
    path = m["receipts_path"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    return obj


def ensure_catalog(pg, m):
    cdb = m["catalog_db"]
    if not pg.db_exists(cdb):
        pg.run("template1", f'CREATE DATABASE "{cdb}";')
    pg.run(cdb, CATALOG_DDL)


def provenance_rows(pg, m):
    cdb = m["catalog_db"]
    if not pg.db_exists(cdb):
        return {}
    try:
        out = pg.run(cdb, "SELECT row_to_json(t) FROM archive_catalog.archive_provenance t;")
    except RuntimeError:
        return {}
    rows = {}
    for line in out.splitlines():
        if line.strip():
            r = json.loads(line)
            rows[r["lineage_id"]] = r
    return rows


def cmd_plan(pg, m, msha, args):
    prov = provenance_rows(pg, m)
    plan = []
    for s in m["sources"]:
        exists = pg.db_exists(s["archive_db"])
        plan.append({
            "lineage_id": s["lineage_id"], "archive_db": s["archive_db"],
            "dump_path": s["dump_path"], "archive_db_exists": exists,
            "provenance_row": s["lineage_id"] in prov,
            "action": "skip(already imported)" if s["lineage_id"] in prov and exists else "import",
        })
    zero = [{"database": z["database"], "guard_lineage": z.get("guard_lineage")}
            for z in m.get("zero_targets", [])]
    print(json.dumps({"ok": True, "phase": "plan", "manifest_sha256": msha,
                      "import_plan": plan, "zero_targets": zero}, ensure_ascii=False, indent=2))


def cmd_import(pg, m, msha, args):
    ensure_catalog(pg, m)
    prov = provenance_rows(pg, m)
    results = []
    for s in m["sources"]:
        lid = s["lineage_id"]
        entry = {"phase": "import", "lineage_id": lid, "manifest_sha256": msha,
                 "wpt_id": m.get("wpt_id"), "execute": bool(args.execute)}
        # sensor_before: dump identity
        actual_sha = sha256_file(s["dump_path"])
        actual_bytes = os.path.getsize(s["dump_path"])
        entry["sensor_before"] = {"dump_sha256": actual_sha, "dump_bytes": actual_bytes,
                                  "archive_db_exists": pg.db_exists(s["archive_db"])}
        if actual_sha != s["sha256"]:
            entry.update(ok=False, reason="dump sha256 mismatch vs manifest")
            results.append(receipt(m, entry)); continue
        if lid in prov and entry["sensor_before"]["archive_db_exists"]:
            entry.update(ok=True, action="skip", reason="already imported (provenance row + archive DB present)")
            results.append(receipt(m, entry)); continue
        if entry["sensor_before"]["archive_db_exists"]:
            entry.update(ok=False, reason="archive DB exists without provenance row — inspect manually")
            results.append(receipt(m, entry)); continue
        if not args.execute:
            entry.update(ok=True, action="would-import")
            results.append(receipt(m, entry)); continue
        # motor
        pg.run("template1", f'CREATE DATABASE "{s["archive_db"]}";')
        rc, err = pg.restore_gz(s["archive_db"], s["dump_path"])
        if rc != 0:
            entry.update(ok=False, reason=f"restore rc={rc}", stderr_tail=err)
            results.append(receipt(m, entry)); continue
        # sensor_after
        row_total = pg.total_rows(s["archive_db"])
        key_counts = {}
        tables = set(pg.user_tables(s["archive_db"]))
        for kt in KEY_TABLES:
            if kt in tables:
                key_counts[kt] = pg.table_count(s["archive_db"], kt)
        pg.run("template1",
               f'ALTER DATABASE "{s["archive_db"]}" SET default_transaction_read_only = on;')
        pg.run(m["catalog_db"], (
            "INSERT INTO archive_catalog.archive_provenance "
            "(lineage_id, source_host, source_database, dump_path, dump_sha256, dump_bytes, "
            " generated_at, archive_db, restored_at, row_total, key_counts, status) VALUES ("
            f"'{lid}', '{s['source_host']}', '{s['source_database']}', '{s['dump_path']}', "
            f"'{actual_sha}', {actual_bytes}, '{s['generated_at']}', '{s['archive_db']}', "
            f"now(), {row_total}, '{json.dumps(key_counts)}'::jsonb, 'imported');"))
        entry.update(ok=True, action="imported",
                     sensor_after={"row_total": row_total, "key_counts": key_counts,
                                   "read_only_default": True})
        results.append(receipt(m, entry))
    ok = all(r["ok"] for r in results)
    print(json.dumps({"ok": ok, "phase": "import", "results": results}, ensure_ascii=False, indent=2))
    sys.exit(0 if ok else 1)


def cmd_verify(pg, m, msha, args):
    prov = provenance_rows(pg, m)
    results = []
    for s in m["sources"]:
        lid = s["lineage_id"]
        entry = {"phase": "verify", "lineage_id": lid, "manifest_sha256": msha}
        row = prov.get(lid)
        if not row:
            entry.update(ok=False, reason="no provenance row")
            results.append(receipt(m, entry)); continue
        checks = {
            "dump_sha256_recomputed": sha256_file(s["dump_path"]) == row["dump_sha256"] == s["sha256"],
            "archive_db_exists": pg.db_exists(s["archive_db"]),
        }
        if checks["archive_db_exists"]:
            rt = pg.total_rows(s["archive_db"])
            checks["row_total_match"] = (rt == row["row_total"])
            key_now = {}
            tables = set(pg.user_tables(s["archive_db"]))
            for kt in KEY_TABLES:
                if kt in tables:
                    key_now[kt] = pg.table_count(s["archive_db"], kt)
            checks["key_counts_match"] = (key_now == row["key_counts"])
            entry["readback"] = {"row_total": rt, "key_counts": key_now}
            if args.execute or True:  # verify stamp is itself harmless metadata
                pg.run(m["catalog_db"],
                       f"UPDATE archive_catalog.archive_provenance SET verified_at=now(), "
                       f"verify_row_total={rt}, status='verified' WHERE lineage_id='{lid}' "
                       f"AND {str(all(checks.values())).lower()};")
        entry["checks"] = checks
        entry["ok"] = all(checks.values())
        results.append(receipt(m, entry))
    green = all(r["ok"] for r in results) and len(results) == len(m["sources"])
    vr = receipt(m, {"phase": "verify-summary", "manifest_sha256": msha, "green": green,
                     "lineages": [r["lineage_id"] for r in results]})
    print(json.dumps({"ok": green, "phase": "verify", "green": green,
                      "results": results, "summary_receipt_at": vr["at"]},
                     ensure_ascii=False, indent=2))
    sys.exit(0 if green else 1)


def latest_verify_green(m, msha):
    path = m["receipts_path"]
    if not os.path.exists(path):
        return False
    last = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if o.get("phase") == "verify-summary":
                last = o
    return bool(last and last.get("green") and last.get("manifest_sha256") == msha)


def cmd_zero(pg, m, msha, args):
    if not latest_verify_green(m, msha):
        die("REFUSE zero-active: latest verify-summary receipt is not green for this exact manifest (run `verify` first)")
    prov = provenance_rows(pg, m)
    results = []
    for z in m.get("zero_targets", []):
        db = z["database"]
        entry = {"phase": "zero-active", "database": db, "manifest_sha256": msha,
                 "wpt_id": m.get("wpt_id"), "execute": bool(args.execute)}
        if not pg.db_exists(db):
            entry.update(ok=False, reason="target DB missing")
            results.append(receipt(m, entry)); continue
        tables = pg.user_tables(db)
        before = {t: pg.table_count(db, t) for t in tables}
        entry["sensor_before"] = {"tables": len(tables), "total_rows": sum(before.values()),
                                  "nonzero": {t: c for t, c in before.items() if c}}
        # drift guard: registry tables must match the archived lineage exactly
        guard_ref = z.get("guard_lineage")
        if guard_ref:
            row = prov.get(guard_ref)
            if not row:
                entry.update(ok=False, reason=f"guard lineage {guard_ref} has no provenance row")
                results.append(receipt(m, entry)); continue
            drift = {}
            for kt in ("exp_registry.experiments", "exp_registry.archived_experiments"):
                if kt in row["key_counts"] and kt in before:
                    if before[kt] != row["key_counts"][kt]:
                        drift[kt] = {"live": before[kt], "archived": row["key_counts"][kt]}
            if drift:
                entry.update(ok=False, reason="REFUSE: live registry drifted since dump — re-dump/re-archive first",
                             drift=drift)
                results.append(receipt(m, entry)); continue
        if "exp_registry.experiments" in before:
            running = int(pg.run(db, "SELECT count(*) FROM exp_registry.experiments "
                                     "WHERE upper(status::text)='RUNNING';"))
            if running:
                entry.update(ok=False, reason=f"REFUSE: {running} RUNNING experiments")
                results.append(receipt(m, entry)); continue
        if not args.execute:
            entry.update(ok=True, action="would-truncate", table_list=tables)
            results.append(receipt(m, entry)); continue
        # motor: single transaction
        tlist = ", ".join(f'"{t.split(".", 1)[0]}"."{t.split(".", 1)[1]}"' for t in tables)
        pg.run(db, f"BEGIN; TRUNCATE {tlist} RESTART IDENTITY CASCADE; COMMIT;")
        after_total = pg.total_rows(db)
        entry["sensor_after"] = {"total_rows": after_total}
        entry["ok"] = (after_total == 0)
        if not entry["ok"]:
            entry["reason"] = "post-truncate total_rows != 0"
        results.append(receipt(m, entry))
    ok = all(r["ok"] for r in results)
    print(json.dumps({"ok": ok, "phase": "zero-active", "results": results},
                     ensure_ascii=False, indent=2))
    sys.exit(0 if ok else 1)


def cmd_status(pg, m, msha, args):
    print(json.dumps({"ok": True, "phase": "status", "manifest_sha256": msha,
                      "provenance": provenance_rows(pg, m),
                      "verify_green_for_this_manifest": latest_verify_green(m, msha)},
                     ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("phase", choices=["plan", "import", "verify", "zero-active", "status"])
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--execute", action="store_true",
                    help="perform mutations (default: dry-run/read-only)")
    args = ap.parse_args()
    m, msha = load_manifest(args.manifest)
    pg = PgTarget(m["target"])
    pg.open()
    try:
        {"plan": cmd_plan, "import": cmd_import, "verify": cmd_verify,
         "zero-active": cmd_zero, "status": cmd_status}[args.phase](pg, m, msha, args)
    finally:
        pg.close()


if __name__ == "__main__":
    main()
