#!/usr/bin/env bash
set -euo pipefail

# Query bh_skill_cache in Work-memory.
# Usage: skill-cache-query.sh [domain] [--all]
#   skill-cache-query.sh icd        → list icd domain entries
#   skill-cache-query.sh --all      → list all entries
#   skill-cache-query.sh            → list all entries (default)

domain="${1:-}"
# mem68464: this host's own Work-memory PG (lib/workmem_pg.py --psql-args), not a hard-coded <IP>.
PG_ROUTE="$(python3 "$(dirname "$(readlink -f "$0")")/../lib/workmem_pg.py" --psql-args 2>/dev/null || echo "-h <IP> -p 5432")"

if [ "$domain" = "--all" ] || [ -z "$domain" ]; then
  psql $PG_ROUTE -U arthur0824hao -d "Work-memory" -c \
    "SELECT domain, skill_key, category, summary FROM bh_skill_cache ORDER BY domain, skill_key;"
else
  psql $PG_ROUTE -U arthur0824hao -d "Work-memory" -c \
    "SELECT skill_key, category, summary, evidence FROM bh_skill_cache WHERE domain = '$domain' ORDER BY skill_key;"
fi
