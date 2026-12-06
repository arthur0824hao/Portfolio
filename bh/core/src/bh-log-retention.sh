#!/usr/bin/env bash
set -euo pipefail
# ═══════════════════════════════════════════════════════════════════════════════
# ⚠ QUARANTINED / SUPERSEDED-CANDIDATE — DO NOT WIRE, THAW, OR ADD A CALLER
# ───────────────────────────────────────────────────────────────────────────────
# Shrike diagnosis 2026-07-11 (mem35790 + .bh/artifacts/shrike/finch-524-retention-
# parity-intended-plan-review-20260711.md); Finch (BH owner) containment mem35792.
#
# This is NOT a ready v4 executor "just needing a freeze thaw". It is a cross-
# generation script (added 6230dd09 2026-05-23) that was NEVER wired to the
# canonical observer bh-log-retention.py (v4 8dd390ee added no Python→core edge).
# It last ran via BH.cron.log-retention until 2026-06-27 (file_deleted=22); the
# 2026-06-28 dino4ur freeze then disabled that cron. It stays disabled.
#
# Known gaps — ALL must be closed before any reactivation (repair → finch-524):
#   • surface mismatch: observer counts log-events.jsonl; this deletes bh_logs.ts
#     + rewrites bh-unified.jsonl (count/parity surface ≠ delete surface)
#   • no freeze-clear marker check     • no archive-before-delete / verify-recover
#   • no DB transaction / file rollback • mv clobbers concurrent appends (no lock)
#   • DB exception swallowed as db_deleted=0 (silent failure) • no typed negative PAT
#
# Repair owned by Finch (Finch.BHLog.P523.Q3Retention30dCron / finch-524).
# Shrike holds the frozen acceptance contract + independent negative/visual PAT.
# ───────────────────────────────────────────────────────────────────────────────
# Fail-closed quarantine guard (defense-in-depth beyond the disabled cron): refuse
# to run unless an operator explicitly acknowledges the destructive quarantined state.
if [ "${BH_LOG_RETENTION_CORE_QUARANTINE_OVERRIDE:-}" != "I-ACCEPT-QUARANTINED-DESTRUCTIVE-RUN" ]; then
    echo "bh-log-retention.sh: QUARANTINED (superseded-candidate) — refusing to run." >&2
    echo "  Destructive + surface-mismatch + missing archive/lock/rollback/PAT (see header)." >&2
    echo "  Repair is owned under finch-524. To force a bounded diagnostic run, set" >&2
    echo "  BH_LOG_RETENTION_CORE_QUARANTINE_OVERRIDE=I-ACCEPT-QUARANTINED-DESTRUCTIVE-RUN." >&2
    exit 3
fi
WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
RETENTION_DAYS="${BH_LOG_RETENTION_DAYS:-30}"
LOG_FILE="$WORK_ROOT/.bh/sentinel-log/bh-unified.jsonl"
TS="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
CUTOFF="$(date -u -d "${RETENTION_DAYS} days ago" '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || date -u -v-${RETENTION_DAYS}d '+%Y-%m-%dT%H:%M:%SZ')"

deleted_db=0
deleted_file=0

# DB retention
db_deleted=$(python3 -c "
import psycopg2, sys
try:
    sys.path.insert(0, '$WORK_ROOT/.bh/scripts/lib')
    from workmem_pg import connect_kwargs  # this host's own Work-memory PG (mem68464)
    conn = psycopg2.connect(**connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute('DELETE FROM bh_logs WHERE ts < now() - interval \'${RETENTION_DAYS} days\'')
    print(cur.rowcount)
    conn.close()
except Exception as e:
    print(0, file=sys.stderr)
    print(0)
" 2>/dev/null || echo 0)
deleted_db="$db_deleted"

# JSONL file retention: keep only lines newer than cutoff
if [ -f "$LOG_FILE" ]; then
    total_before=$(wc -l < "$LOG_FILE")
    tmp="$LOG_FILE.tmp.$$"
    python3 -c "
import json, sys
cutoff = '$CUTOFF'
kept = 0
with open('$LOG_FILE', 'r') as f, open('$tmp', 'w') as out:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if obj.get('ts', '') >= cutoff:
                out.write(line + '\n')
                kept += 1
        except json.JSONDecodeError:
            out.write(line + '\n')
            kept += 1
print(kept)
" 2>/dev/null
    mv "$tmp" "$LOG_FILE"
    total_after=$(wc -l < "$LOG_FILE")
    deleted_file=$((total_before - total_after))
fi

printf '[%s] BH.cron.log-retention retention=%sd db_deleted=%s file_deleted=%s\n' "$TS" "$RETENTION_DAYS" "$deleted_db" "$deleted_file"
