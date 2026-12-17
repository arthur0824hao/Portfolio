#!/usr/bin/env bash
set -u
WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
target="$WORK_ROOT/.bh/modules/shell/hooks/pretool-memory-first.sh"
if [ -f "$target" ]; then
  exec bash "$target" "$@"
fi
printf 'pretool_memory_first=fail_open missing=%s\n' "$target" >&2
exit 0
