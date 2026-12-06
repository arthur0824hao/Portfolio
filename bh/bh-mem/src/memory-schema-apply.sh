#!/usr/bin/env bash
# memory-schema-apply.sh — reapply / drift-gate the tracked Work-memory lifecycle DB functions.
# Finch 2026-06-26 (WPT Finch.BH.MemorySchemaSqlSourceExtraction, Aster route mem30174).
#
# WHY: set_memory_lifecycle_status / create_memory_correction_link / validate_memory_type were created
# live-only (absent from init.sql / migrate-v2 / migrate-v3) → a fresh rebuild-from-migrations would lose
# them, incl. the 2026-06-26 procedural-floor fix (mem30168). The tracked source is now
# migrate-v4-lifecycle-correction-functions.sql; this nerve (re)applies or drift-checks it.
#
# Usage:
#   bh memory-schema-apply            # apply the v4 lifecycle-correction migration (idempotent)
#   bh memory-schema-apply --check    # drift-gate: live function defs vs source? exit 1 if drift
set -uo pipefail
WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
DB="Work-memory"
MIG="$WORK_ROOT/Project/skills/skills/skill-system-memory/migrate-v4-lifecycle-correction-functions.sql"

if [ ! -f "$MIG" ]; then
  printf 'MEMORY_SCHEMA_APPLY_FAIL missing migration: %s\n' "$MIG" >&2
  exit 2
fi

mode="${1:-apply}"

# --help / -h: print usage and exit — must NOT fall through to apply (Aster MemorySchemaApplyHardening task 1).
if [ "$mode" = "--help" ] || [ "$mode" = "-h" ]; then
  sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
fi
# Reject unknown args explicitly — only {( no-arg ), apply, --check} are valid. A typo must NOT silently apply.
if [ "$mode" != "apply" ] && [ "$mode" != "--check" ]; then
  printf 'memory-schema-apply: unknown argument %q (valid: --check | apply | --help)\n' "$mode" >&2
  exit 2
fi

if [ "$mode" = "--check" ]; then
  # Drift gate (Finch 2026-06-26, MemorySchemaApplyHardening expanded scope, Aster mem30182):
  #   Tier-1 COVERAGE — every live non-extension app function + every live public trigger must be DEFINED
  #     in SOME tracked .sql (init.sql / migrate-v*). Catches "live-only, untracked → rebuild-loss" for ALL
  #     objects (not just the 3 lifecycle fns; now covers sync_memory_tags + triggers too).
  #   Tier-2 BODY — the v4-managed functions are stored verbatim (pg_get_functiondef); exact-match their
  #     live body against migrate-v4 to catch a live hotfix that wasn't committed.
  python3 - "$MIG" "$DB" <<'PY'
import sys, os, glob, psycopg2
mig_path, db = sys.argv[1], sys.argv[2]
skill_dir = os.path.dirname(mig_path)
tracked = "".join(open(f).read() for f in sorted(glob.glob(os.path.join(skill_dir, "*.sql"))))
tl = tracked.lower()
v4 = open(mig_path).read()
c = psycopg2.connect(host="localhost", dbname=db); cur = c.cursor()
drift = []

# Tier-1 coverage: app (non-extension) functions
cur.execute("""SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='public'
    AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=p.oid AND d.deptype='e')
  ORDER BY p.proname""")
app_fns = sorted({r[0] for r in cur.fetchall()})
for name in app_fns:
    nl = name.lower()
    if f"function {nl}(" not in tl and f"function {nl} (" not in tl:
        drift.append(f"function {name}: live but NOT defined in any tracked .sql (untracked → rebuild-loss)")

# Tier-1 coverage: triggers on public tables
cur.execute("""SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
  WHERE NOT t.tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY t.tgname""")
for (tg,) in cur.fetchall():
    if f"trigger {tg.lower()}" not in tl:
        drift.append(f"trigger {tg}: live but NOT in any tracked .sql")

# Tier-2 body drift: the migrate-v4 verbatim set
for fn in ("validate_memory_type", "set_memory_lifecycle_status", "create_memory_correction_link", "sync_memory_tags"):
    cur.execute("SELECT pg_get_functiondef(oid) FROM pg_proc WHERE proname=%s", (fn,))
    row = cur.fetchone()
    if row and row[0].strip() not in v4:
        drift.append(f"{fn}: live body differs from migrate-v4 verbatim source (body drift)")
c.close()
if drift:
    print("MEMORY_SCHEMA_DRIFT:")
    for d in drift: print("  -", d)
    print("→ reapply source (`bh memory-schema-apply`), or extract the untracked object into a tracked .sql.")
    sys.exit(1)
print(f"MEMORY_SCHEMA_OK: {len(app_fns)} app functions + triggers all tracked; v4 bodies match (no drift).")
PY
  exit $?
fi

# Apply mode (idempotent: all CREATE OR REPLACE + DROP TRIGGER IF EXISTS).
python3 - "$MIG" "$DB" <<'PY'
import sys, psycopg2
mig_path, db = sys.argv[1], sys.argv[2]
c = psycopg2.connect(host="localhost", dbname=db); cur = c.cursor()
try:
    cur.execute(open(mig_path).read()); c.commit()
    print(f"MEMORY_SCHEMA_APPLIED: {mig_path.split('/')[-1]} (idempotent)")
except Exception as e:
    c.rollback(); print("MEMORY_SCHEMA_APPLY_FAIL:", str(e)[:200], file=sys.stderr); sys.exit(1)
finally:
    c.close()
PY
