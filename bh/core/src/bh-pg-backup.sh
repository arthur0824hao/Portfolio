#!/usr/bin/env bash
set -euo pipefail

export WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"
ROUTE_HELPER="$SCRIPT_DIR/../lib/workmem_pg.py"
# Default: $WORK_ROOT/.bh/backup/pg, the same relative path on every cluster (Arthur approved 2026-10-01,
# mem 1000000018; inside ~ on the experiment hosts). The script still never creates it: a host without the
# folder fails closed. BH_PG_BACKUP_DIR points one run at another existing folder (e.g. a TEMP allocation).
BACKUP_DIR="${BH_PG_BACKUP_DIR:-$WORK_ROOT/.bh/backup/pg}"
PGDATA="${PGDATA:-/datas/node-x/arthur0824hao/postgresql}"
MAX_BACKUPS=7
# Q1 (W22Execute): cap a hung pg_dump — a lock wait / stalled <IP> socket must not wedge a
# cron-fired backup forever (silent no-progress is the worst failure: no fresh dump + no signal).
# `timeout` exit 124 = timed out → surfaced as a distinct diagnosable FAIL (antigen-visible).
PG_DUMP_TIMEOUT="${PG_DUMP_TIMEOUT:-600}"

# --help/--status safe guard (Finch.PGBackupFreezeRestore 2026-07-02): the script had NO arg handling,
# so `bh-pg-backup.sh --help` fell through and triggered a full dump (Aster hit this). Intercept before dumping.
case "${1:-}" in
  -h|--help)
    echo "Usage: bh bh-pg-backup.sh [--help | --status]"
    echo "  (no args)  dump all 4 DBs (Work-memory / arthur-workbench / ExperimentPipeline-database /"
    echo "             FraudDetect-experiment) → \$BACKUP_DIR gz + manifest.json + rolling _latest.sql.gz."
    echo "  --status   show the latest backup manifest, no dump."
    echo "  env        BH_PG_BACKUP_DIR (existing dir, default \$WORK_ROOT/.bh/backup/pg), PG_BIN (pg_dump dir),"
    echo "             BH_PG_BACKUP_USER (dump role, default arthur0824hao)."
    echo "             BH_PG_BACKUP_DBS (space-separated subset, default the 4 DBs above)."
    echo "  exit code  0 = all DBs dumped OK; nonzero = at least one dump failed."
    exit 0 ;;
  --status|status)
    echo "backup dir: $BACKUP_DIR"
    if [ -f "$BACKUP_DIR/manifest.json" ]; then cat "$BACKUP_DIR/manifest.json"; echo; else echo "(no manifest yet)"; fi
    exit 0 ;;
esac

# Resolve PostgreSQL client binaries (Finch.PGBackupFreezeRestore 2026-07-02 ROOT CAUSE):
# the keepalive→cron execution context inherits a minimal PATH (/usr/bin:/bin) that lacks the miniconda
# PG install where pg_dump actually lives ($HOME/miniconda3/bin), so a cron-fired backup found no pg_dump
# and dumped 0/4 — while an interactive run (rich PATH) succeeded. That divergence is exactly why 06-27's
# daemon-context fire worked but the post-freeze per-minute-cron fire failed. Make the nerve
# PATH-self-sufficient so it backs up regardless of the caller's PATH (cron / daemon / interactive).
#
# Version (mem68464 aftercare 2026-10-01): pg_dump refuses a server of a newer major, so the first pg_dump on
# PATH is not enough — node-a's system /usr/bin/pg_dump is 14 while its Work-memory is PG18 and node-c is PG17.
# Candidates: PG_BIN when set (exclusive); otherwise the bin dir of every running postmaster on this host
# (pg_dump ships next to postgres), PATH, miniconda, /usr. The highest major wins: a newer pg_dump dumps
# every older server, so one binary covers this host's own PG and the node-c forward.
_pgdump_major() { "$1" --version </dev/null 2>/dev/null | sed -nE 's/^pg_dump \(PostgreSQL\) ([0-9]+).*/\1/p' | head -1; }
_home="$(dirname "$WORK_ROOT")"   # WORK_ROOT=…/Work → parent = user home (…/arthur0824hao)
_cands=()
if [ -n "${PG_BIN:-}" ]; then
  _cands=("$PG_BIN/pg_dump")
else
  for _pid in $(pgrep -x postgres 2>/dev/null || true); do
    _exe="$(readlink "/proc/$_pid/exe" 2>/dev/null)" || continue
    case " ${_cands[*]} " in *" ${_exe%/*}/pg_dump "*) ;; *) _cands+=("${_exe%/*}/pg_dump") ;; esac
  done
  _cands+=("$(command -v pg_dump 2>/dev/null || true)" "$_home/miniconda3/bin/pg_dump" /usr/bin/pg_dump /usr/local/bin/pg_dump)
fi
PG_DUMP=""; _best=0
if [ -n "${PG_BIN:-}" ]; then   # explicit choice: used as given, no version probe: a PAT stub must not run
  [ -x "$PG_BIN/pg_dump" ] && { PG_DUMP="$PG_BIN/pg_dump"; _best="pinned by PG_BIN"; }
else
  for _c in "${_cands[@]}"; do
    [ -n "$_c" ] && [ -x "$_c" ] || continue
    _m="$(_pgdump_major "$_c")"
    if [ -n "$_m" ] && [ "$_m" -gt "$_best" ]; then _best="$_m"; PG_DUMP="$_c"; fi
  done
fi
[ -n "$PG_DUMP" ] || {
  echo "BH_PG_BACKUP FATAL: pg_dump not found next to a running postgres, on PATH or known dirs (set PG_BIN=/path/to/pg/bin)" >&2
  exit 3
}
echo "BH_PG_BACKUP pg_dump=$PG_DUMP (major $_best)"

[ -d "$BACKUP_DIR" ] || {
  echo "BH_PG_BACKUP FATAL: $BACKUP_DIR absent; create only with Arthur exact-path approval or use an existing selected TEMP root" >&2
  exit 3
}
ts="$(date -u '+%Y%m%dT%H%M%SZ')"
failed=0    # any-DB-dump-failure flag → nonzero exit (Finch.PGBackupFreezeRestore acceptance)
ok_count=0  # count of DBs that dumped OK this run (0 = total failure → bail before clobbering manifest)

# Work-memory is node-local; WB/Fraud use the shared route. EP moved to the
# independent node-b PG18 authority, not the renamed stale shared copy.
# Keep the original four-DB backup scope and stream EP through configured SSH.
# BH_PG_BACKUP_DBS (space-separated) narrows the set for a cluster that holds fewer databases (node-b's own PG has
# only Work-memory); dump AND prune use the same list, so other databases' files are never pruned here.
read -r -a DBS <<< "${BH_PG_BACKUP_DBS:-Work-memory arthur-workbench ExperimentPipeline-database FraudDetect-experiment}"
[ "${#DBS[@]}" -gt 0 ] || { echo "BH_PG_BACKUP_DBS is empty" >&2; exit 2; }
for db in "${DBS[@]}"; do
  case "$db" in *[!A-Za-z0-9_-]*) echo "BH_PG_BACKUP_DBS: bad database name '$db'" >&2; exit 2 ;; esac
done
DUMP_USER="${BH_PG_BACKUP_USER:-arthur0824hao}"
EP_DUMP_SCRIPT='set -eu
[ "$(hostname -s)" = node-b ]
[ "$HOME" = /share/node-x/arthur0824hao ]
export PGUSER
unset PGPASSFILE
bin="$HOME/.local/miniconda-pg/envs/pg18-sync/bin"
identity="$("$bin/psql" -X -q -A -t -h <IP> -p 5432 -d ExperimentPipeline-database -v ON_ERROR_STOP=1 -c "SELECT system_identifier::text FROM pg_control_system()")"
[ "$identity" = 7676973015628695582 ] || {
  echo "BH_PG_BACKUP EP_AUTHORITY_MISMATCH" >&2
  exit 3
}
exec "$bin/pg_dump" -h <IP> -p 5432 ExperimentPipeline-database'
errf="$BACKUP_DIR/.pg_dump.stderr"   # capture pg_dump stderr so failures are diagnosable (no more silent 2>/dev/null)
for db in "${DBS[@]}"; do
  out="$BACKUP_DIR/${db}_${ts}.sql.gz"
  if [ "$db" = ExperimentPipeline-database ]; then
    route=""
    printf -v ep_dump_command 'PGUSER=%q\n%s' "$DUMP_USER" "$EP_DUMP_SCRIPT"
    dump=(timeout "$PG_DUMP_TIMEOUT" bash "$SCRIPT_DIR/../bh-ssh.sh" ssh
          -o BatchMode=yes -o ConnectTimeout=10 node-b "$ep_dump_command")
  else
    if route="$(python3 "$ROUTE_HELPER" --db "$db" --shell)"; then
      :
    else
      rc=$?
      echo "BH_PG_BACKUP ROUTE_HELPER_FAILED db=$db helper=$ROUTE_HELPER rc=$rc" >&2
      exit 3
    fi
    dump=(timeout "$PG_DUMP_TIMEOUT" "$PG_DUMP" "$db")
  fi
  if (eval "$route"; export PGUSER="$DUMP_USER"; exec "${dump[@]}") 2>"$errf" | gzip > "$out"; then
    size=$(stat -c%s "$out" 2>/dev/null || echo 0)
    printf '[%s] OK %s → %s (%s bytes)\n' "$ts" "$db" "$out" "$size"
    ok_count=$((ok_count + 1))
  else
    rc=${PIPESTATUS[0]}   # first stmt in else: capture the pg_dump/timeout exit before it's clobbered
    if [ "$rc" -eq 124 ]; then
      printf '[%s] FAIL %s — pg_dump TIMED OUT after %ss (rc=124; hung lock/socket?)\n' "$ts" "$db" "$PG_DUMP_TIMEOUT"
    else
      printf '[%s] FAIL %s — %s\n' "$ts" "$db" "$(head -1 "$errf" 2>/dev/null || echo 'unknown pg_dump error')"
    fi
    rm -f "$out"
    failed=1
  fi
done
rm -f "$errf"

# Total failure (no DB dumped): bail now, BEFORE prune/manifest — so we neither hit the empty-glob
# `ls` crash under `set -o pipefail` nor clobber the last-good manifest.json with an empty databases[].
if [ "$ok_count" -eq 0 ]; then
  printf 'BH_PG_BACKUP TOTAL-FAIL ts=%s dir=%s (0/${#DBS[@]} DBs dumped — manifest/latest left untouched)\n' "$ts" "$BACKUP_DIR" >&2
  exit 1
fi

# Prune old timestamped backups (keep last MAX_BACKUPS per db; never prune _latest).
# `|| true`: a db that has never succeeded has no matching files → `ls` glob fails under pipefail;
# that must not abort the whole script (we still want manifest/latest for the DBs that DID succeed).
for db in "${DBS[@]}"; do
  ls -t "$BACKUP_DIR/${db}_"*T*Z.sql.gz 2>/dev/null | tail -n +$((MAX_BACKUPS + 1)) | xargs -r rm -f || true
done

# Archive wrapper owns the published manifest; standalone backup keeps its historic manifest.
if [ "${BH_PG_BACKUP_WRITE_MANIFEST:-1}" = 1 ]; then
  printf '{"generated_at":"%s","databases":[' "$ts" > "$BACKUP_DIR/manifest.json"
  first=true
  for f in "$BACKUP_DIR"/*_${ts}.sql.gz; do
    [ -f "$f" ] || continue
    name=$(basename "$f")
    size=$(stat -c%s "$f" 2>/dev/null || echo 0)
    $first || printf ',' >> "$BACKUP_DIR/manifest.json"
    printf '{"file":"%s","bytes":%s}' "$name" "$size" >> "$BACKUP_DIR/manifest.json"
    first=false
  done
  printf ']}\n' >> "$BACKUP_DIR/manifest.json"
fi

# Phoenix rolling latest (Arthur P-Lark choice a, 2026-05-31): retain a local
# compatibility snapshot; do not Git-track DB dumps. Cold archive is the
# versioned, read-back wrapper, not a Git transport or cross-cluster restore.
for f in "$BACKUP_DIR"/*_${ts}.sql.gz; do
  [ -f "$f" ] || continue
  db=$(basename "${f%_${ts}.sql.gz}")
  cp -f "$f" "$BACKUP_DIR/${db}_latest.sql.gz"
done

if [ "$failed" -ne 0 ]; then
  printf 'BH_PG_BACKUP PARTIAL-FAIL ts=%s dir=%s (>=1 DB dump failed — see FAIL lines above)\n' "$ts" "$BACKUP_DIR" >&2
  exit 1
fi
printf 'BH_PG_BACKUP done ts=%s dir=%s (rolling latest updated)\n' "$ts" "$BACKUP_DIR"
