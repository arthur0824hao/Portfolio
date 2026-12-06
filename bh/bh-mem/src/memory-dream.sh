#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Resolve a python WITH psycopg2: cron's minimal PATH resolves `python3` to /usr/bin/python3 (no
# psycopg2), so the DB phases silently SKIP and BH.cron.memory-dream becomes a daily no-op. Prefer the
# conda interpreter, fall back to PATH python. Stays dry-run/non-mutating by default (cron args=cycle).
# (Finch 2026-06-08: fixes the documented memory-dream no-op; memory-dream.py uses sys.executable so the
# DB-touching subphases inherit this same interpreter.)
PY=""
for c in /datas/node-x/arthur0824hao/miniconda3/bin/python3 "$(command -v python3 || true)"; do
  if [ -n "$c" ] && [ -x "$c" ] && "$c" -c 'import psycopg2' 2>/dev/null; then PY="$c"; break; fi
done
[ -z "$PY" ] && { echo '{"error":"memory-dream: no python3 with psycopg2 found"}' >&2; exit 2; }
exec "$PY" "$SCRIPT_DIR/memory-dream.py" "$@"
