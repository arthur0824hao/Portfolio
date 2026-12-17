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
# selected Minun PG18 authority (promoted 2026-12-07). Preserve all node-b
# dated and rolling files by giving the selected authority its own file stem.
# BH_PG_BACKUP_DBS (space-separated) narrows the set for a cluster that holds fewer databases (node-b's own PG has
# only Work-memory); dump AND prune use the same list, so other databases' files are never pruned here.
read -r -a DBS <<< "${BH_PG_BACKUP_DBS:-Work-memory arthur-workbench ExperimentPipeline-database FraudDetect-experiment}"
[ "${#DBS[@]}" -gt 0 ] || { echo "BH_PG_BACKUP_DBS is empty" >&2; exit 2; }
for db in "${DBS[@]}"; do
  case "$db" in *[!A-Za-z0-9_-]*) echo "BH_PG_BACKUP_DBS: bad database name '$db'" >&2; exit 2 ;; esac
done
# One local lock covers dated files, rolling aliases, and the shared manifest.
# Retain its existing filename so in-flight Work-memory producers still serialize.
backup_root="$(realpath -e -- "$WORK_ROOT")"
backup_dir_real="$(realpath -e -- "$BACKUP_DIR")"
case "$backup_dir_real" in
  "$backup_root"/*) BACKUP_DIR="$backup_dir_real" ;;
  *) echo "BH_PG_BACKUP backup dir is outside local Work custody: $BACKUP_DIR" >&2; exit 3 ;;
esac
lock="$BACKUP_DIR/.work-memory-backup.lock"
if [ -L "$lock" ] || { [ -e "$lock" ] && [ ! -f "$lock" ]; }; then
  echo "BH_PG_BACKUP invalid backup lock: $lock" >&2
  exit 3
fi
exec {backup_lock}>>"$lock"
flock -n "$backup_lock" || { echo "BH_PG_BACKUP backup is already running" >&2; exit 3; }
stage="$(mktemp -d -- "$BACKUP_DIR/.pg-backup.pending.XXXXXXXX")"
custody=(python3 -B "$SCRIPT_DIR/../lib/pg_backup_custody.py" "$WORK_ROOT")
mover="$SCRIPT_DIR/../bh-safe-unlink-core.py"
finish_stage() {
  if ! rmdir -- "$stage" 2>/dev/null; then
    printf 'BH_PG_BACKUP staged evidence retained at %s\n' "$stage" >&2
  fi
}
trap finish_stage EXIT
DUMP_USER="${BH_PG_BACKUP_USER:-arthur0824hao}"
EP_DATABASE=ExperimentPipeline-database
EP_SYSTEM_ID=7701297189142633273
EP_FILE_STEM="${EP_DATABASE}_minun-${EP_SYSTEM_ID}"
EP_DUMP_SCRIPT='set -eu
[ "$(hostname -s)" = node-c ]
[ "$HOME" = /datas/node-x/arthur0824hao ]
export PGUSER PGCONNECT_TIMEOUT=4
unset PGPASSFILE
socket="$HOME/.local/state/bh-pg-minun18"
bin="$HOME/miniconda3/envs/pg18/bin"
export EP_SYSTEM_ID
python3 -B - <<\EP_AUTHORITY_PY
from pathlib import Path
import json
home = Path.home()
runtime = json.loads((home / ".local/share/ep-cli/runtime.json").read_text())
authority = runtime.get("database_authority", "")
if runtime.get("transport") != "direct" or not authority.startswith("node-c:5432/ExperimentPipeline-database（"):
    raise SystemExit("BH_PG_BACKUP EP_RUNTIME_AUTHORITY_MISMATCH")
EP_AUTHORITY_PY
check_identity() {
    "$bin/psql" -XqAtw -h "$socket" -p 5432 -d ExperimentPipeline-database -v ON_ERROR_STOP=1 -c "SELECT current_database(),(SELECT system_identifier FROM pg_control_system()),pg_is_in_recovery()"
}
[ "$(check_identity)" = "ExperimentPipeline-database|$EP_SYSTEM_ID|f" ] || {
    echo "BH_PG_BACKUP EP_AUTHORITY_MISMATCH" >&2
    exit 3
}
"$bin/pg_dump" -w --lock-wait-timeout=10000 -h "$socket" -p 5432 ExperimentPipeline-database
[ "$(check_identity)" = "ExperimentPipeline-database|$EP_SYSTEM_ID|f" ] || {
    echo "BH_PG_BACKUP EP_AUTHORITY_MOVED_DURING_DUMP" >&2
    exit 3
}'
backup_stem() {
  if [ "$1" = "$EP_DATABASE" ]; then
    printf "%s" "$EP_FILE_STEM"
  else
    printf "%s" "$1"
  fi
}
attempted_stems=()
completed_stems=()
completed_names=()
for db in "${DBS[@]}"; do
  stem="$(backup_stem "$db")"
  case " ${attempted_stems[*]} " in *" $stem "*) continue ;; esac
  attempted_stems+=("$stem")
  out="$BACKUP_DIR/${stem}_${ts}.sql.gz"
  if [ "$db" = ExperimentPipeline-database ]; then
    route=""
    printf -v ep_dump_command 'PGUSER=%q\nEP_SYSTEM_ID=%q\n%s' "$DUMP_USER" "$EP_SYSTEM_ID" "$EP_DUMP_SCRIPT"
    dump=(timeout "$PG_DUMP_TIMEOUT" bash "$SCRIPT_DIR/../bh-ssh.sh" ssh
          -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes
          -o ProxyJump=none -o ProxyCommand=none node-c "$ep_dump_command")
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
  dump_out="$stage/$stem.sql.gz"
  errf="$stage/$stem.stderr"
  if (eval "$route"; export PGUSER="$DUMP_USER"; exec "${dump[@]}") 2>"$errf" | gzip > "$dump_out"; then
    if ! "${custody[@]}" publish "$dump_out" "$out" "$BACKUP_DIR/${stem}_latest.sql.gz" "$stem"; then
      printf '[%s] FAIL %s — staged publish failed; evidence retained\n' "$ts" "$db"
      failed=1
      continue
    fi
    # A zero-length pg_dump stderr has no data. Preserve actual diagnostics.
    if [ ! -s "$errf" ]; then unlink -- "$errf"; fi
    size=$(stat -c%s -- "$out")
    printf '[%s] OK %s → %s (%s bytes)\n' "$ts" "$db" "$out" "$size"
    completed_stems+=("$stem")
    completed_names+=("${out##*/}")
    ok_count=$((ok_count + 1))
  else
    rc=${PIPESTATUS[0]}
    if [ "$rc" -eq 124 ]; then
      printf '[%s] FAIL %s — pg_dump TIMED OUT after %ss (rc=124; hung lock/socket?)\n' "$ts" "$db" "$PG_DUMP_TIMEOUT"
    else
      printf '[%s] FAIL %s — %s\n' "$ts" "$db" "$(head -1 -- "$errf" 2>/dev/null || echo 'unknown backup error')"
    fi
    failed=1
  fi
done

if [ "$ok_count" -eq 0 ]; then
  printf 'BH_PG_BACKUP TOTAL-FAIL ts=%s dir=%s (0/%s DBs dumped — manifest/latest left untouched)\n' "$ts" "$BACKUP_DIR" "${#DBS[@]}" >&2
  exit 1
fi

# Only successful selected stems are eligible. The mover journals and verifies
# each expired date, including the Minun authority-qualified EP snapshots.
if ! "${custody[@]}" retain "$mover" "$BACKUP_DIR" "$MAX_BACKUPS" "${completed_stems[@]}"; then
  echo "BH_PG_BACKUP retention incomplete; consult custody receipt for exact state" >&2
  failed=1
fi

# Archive wrapper owns its own published manifest. Preserve any standalone
# preimage separately before an atomic replacement.
if [ "${BH_PG_BACKUP_WRITE_MANIFEST:-1}" = 1 ] &&
   ! "${custody[@]}" manifest "$stage/manifest.json" "$BACKUP_DIR/manifest.json" "$ts" "${completed_names[@]}"; then
  echo "BH_PG_BACKUP standalone manifest publication failed" >&2
  failed=1
fi

if [ "$failed" -ne 0 ]; then
  printf 'BH_PG_BACKUP PARTIAL-FAIL ts=%s dir=%s (>=1 DB dump failed — see FAIL lines above)\n' "$ts" "$BACKUP_DIR" >&2
  exit 1
fi
printf 'BH_PG_BACKUP done ts=%s dir=%s (rolling latest updated)\n' "$ts" "$BACKUP_DIR"
