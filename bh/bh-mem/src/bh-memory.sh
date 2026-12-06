#!/usr/bin/env bash
set -euo pipefail

WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
MEM_PY="$WORK_ROOT/Project/BH-skills/skills/system/skill-system-memory/scripts/mem.py"

if [ ! -f "$MEM_PY" ]; then
  printf 'BH_MEMORY_COMPAT_MISSING mem.py=%s\n' "$MEM_PY" >&2
  exit 127
fi

# Interpreter resolution, not PATH roulette (Woodpecker 2026-08-05, Arthur「去把你所有按鈕修好」):
# mem.py needs psycopg2. Bare `python3` means memory search works or explodes depending on who called
# us — the Workbench server relaunched at boot with a conda-less PATH resolved /usr/bin/python3, and the
# WB memory button came back with a raw ModuleNotFoundError traceback. Same failure shape as the inbox
# button (see .bh/scripts/tests/wb-button-python-path-ncs.sh).
BH_PY="${BH_PYTHON:-}"
if [ -z "$BH_PY" ]; then
  for _c in "${HOME}/miniconda3/bin/python3" python3; do
    if command -v "$_c" >/dev/null 2>&1; then BH_PY="$_c"; break; fi
  done
fi
[ -n "$BH_PY" ] || BH_PY=python3

# Help bypasses store/search probes, attribution logs and memory-id postprocessing.
if [ "${1:-}" = "store" ] || [ "${1:-}" = "search" ]; then
  for _bhm_arg in "$@"; do
    if [ "$_bhm_arg" = "--help" ] || [ "$_bhm_arg" = "-h" ]; then
      exec "$BH_PY" "$MEM_PY" "$@"
    fi
  done
fi

export SKILL_PGDATABASE="${SKILL_PGDATABASE:-Work-memory}"

# mem68464: every cluster owns its Work-memory PG. With no PGHOST in env (cron, systemd, a bare
# subprocess) mem.py would fall to libpq/localhost defaults — on node-a, 5432 is the node-c forward.
# Resolve THIS host's own route from the host env file / cluster config. An explicit env PGHOST wins.
if [ -z "${PGHOST:-}" ]; then
  _wm_route="$("$BH_PY" "$WORK_ROOT/.bh/scripts/lib/workmem_pg.py" --shell 2>/dev/null || true)"
  if [ -n "$_wm_route" ]; then eval "$_wm_route"; fi
fi


ACCESS_LOG="$WORK_ROOT/.bh/sentinel-log/memory-access.jsonl"
PG_IDENTITY_LOG="$WORK_ROOT/.bh/sentinel-log/memory-pg-identity-cutover.jsonl"

# All seat operations share one identity resolver. Labels select the expected
# login, never authority: PostgreSQL authenticates the seat and enforces its ACL.
# Missing identity/credentials fail closed; no probe falls back to an owner.
_bhm_resolve_agent() {
  local v role native_rc=0
  # Backfilled OMP has no injected seat environment. Prefer the existing
  # launcher/process sensor; stale pane/name labels cannot override it.
  role="$(timeout 30 "$BH_PY" -B -c '
import os
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / ".bh/scripts/lib"))
from husk_observed import current
try:
    observed = current(root)
except ValueError as exc:
    if str(exc) in {"CURRENT_BINDING_NOT_FOUND", "HERDR_KERNEL_ANCESTRY_MISSING"}:
        sys.exit(3)
    raise
except PermissionError as exc:
    # SSH can end at a non-dumpable sshd, even with the same Unix UID.
    target = Path(exc.filename or "")
    if (target.name == "exe" and target.parent.parent == Path("/proc")
            and (target.parent.stat().st_uid != os.geteuid()
                 or (target.parent / "comm").read_text().strip() == "sshd")):
        sys.exit(3)
    raise
print(observed["id"].lower())
' "$WORK_ROOT" 2>/dev/null)" || native_rc=$?
  if [ "$native_rc" -eq 0 ] && [ -n "$role" ]; then
    printf '%s' "$role"; return 0
  fi
  if [ "$native_rc" -ne 3 ]; then
    printf 'unknown'; return 0
  fi
  v="$(printf '%s' "${INBOX_FROM:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
  [ -n "$v" ] && { printf '%s' "$v"; return 0; }
  v="$(printf '%s' "${BH_INBOX_SOURCE:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
  [ -n "$v" ] && [ "$v" != "unknown" ] && { printf '%s' "$v"; return 0; }
  v="$(printf '%s' "${BH_SEAT:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
  [ -n "$v" ] && [ "$v" != "unknown" ] && { printf '%s' "$v"; return 0; }
  role="$(timeout 5 bash "$WORK_ROOT/.bh/scripts/sensors/pane-resolve.sh" --role "${TMUX_PANE:-}" 2>/dev/null \
    | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]' || true)"
  [ -n "$role" ] && [ "$role" != "unknown" ] && { printf '%s' "$role"; return 0; }
  for v in "${CLAUDE_AGENT_NAME:-}" "${AGENT_NAME:-}"; do
    v="$(printf '%s' "$v" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
    [ -n "$v" ] && { printf '%s' "$v"; return 0; }
  done
  printf 'unknown'
}

_bhm_new_correlation_id() {
  local value=""
  if [ -r /proc/sys/kernel/random/uuid ]; then
    value="$(cat /proc/sys/kernel/random/uuid 2>/dev/null || true)"
  fi
  if [ -z "$value" ]; then
    value="$(date -u '+%Y%m%dT%H%M%S%N')-$$-${RANDOM:-0}"
  fi
  printf '%s' "$value"
}

_bh_pg_identity_cutover() {
  local agent="$1" correlation_id="$2"
  local ts
  ts="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  # Current CORE06 restores Lark; Dots uses its canonical role.
  case "$agent" in dots) agent="lark" ;; esac
  if [ -z "$agent" ] || [ "$agent" = "unknown" ]; then
    printf 'MEM_IDENTITY_UNRESOLVED\n' >&2
    return 78
  fi
  local role="agent_${agent//-/_}"
  if [ -n "${BH_MEMORY_WRITE_PGUSER:-}" ] && [ "$BH_MEMORY_WRITE_PGUSER" != "$role" ]; then
    printf 'MEM_IDENTITY_OVERRIDE_MISMATCH\n' >&2
    return 78
  fi
  export PGUSER="$role" BH_MEMORY_STORE_AGENT="$agent"
  export PGPASSFILE="${BH_PG_PASSFILE_DIR:-$HOME/.config/bh/secrets/pg}/${role}.pgpass"
  # Never let inherited service/password/role options substitute another login.
  unset PGPASSWORD PGSERVICE PGSERVICEFILE
  export PGOPTIONS="-c role=bh_agent_base"
  _bhm_identity_outcome="resolved:${agent}"
  # Only search has a matching terminal/access receipt.
  [ -n "$correlation_id" ] || return 0
  mkdir -p "$(dirname "$PG_IDENTITY_LOG")" 2>/dev/null || true
  printf '{"ts":"%s","event":"start","correlation_id":"%s","outcome":"%s","agent":"%s","tmux_pane":"%s"}\n' \
    "$ts" "$correlation_id" "$_bhm_identity_outcome" "$agent" "${TMUX_PANE:-}" \
    >> "$PG_IDENTITY_LOG" 2>/dev/null || true
}

_bh_pg_identity_terminal() {
  local agent="$1" correlation_id="$2" outcome="$3" terminal="$4" error="${5:-}"
  local ts safe_error
  ts="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  mkdir -p "$(dirname "$PG_IDENTITY_LOG")" 2>/dev/null || true
  if [ -n "$error" ]; then
    safe_error="$(printf '%s' "$error" | tr '"' "'" | tr '\n' ' ' | head -c 240)"
    printf '{"ts":"%s","event":"terminal","correlation_id":"%s","outcome":"%s","agent":"%s","terminal":"%s","error":"%s","tmux_pane":"%s"}\n' \
      "$ts" "$correlation_id" "$outcome" "$agent" "$terminal" "$safe_error" "${TMUX_PANE:-}" \
      >> "$PG_IDENTITY_LOG" 2>/dev/null || true
  else
    printf '{"ts":"%s","event":"terminal","correlation_id":"%s","outcome":"%s","agent":"%s","terminal":"%s","tmux_pane":"%s"}\n' \
      "$ts" "$correlation_id" "$outcome" "$agent" "$terminal" "${TMUX_PANE:-}" \
      >> "$PG_IDENTITY_LOG" 2>/dev/null || true
  fi
}

# Woodpecker.BH.MemoryPGCanonicalWithDegradedFallback.20260807 — the statusline half of Arthur's
# 2026-08-06 ruling (P-D-woodpecker-memory-canonical-layer-decision Q1 = A + C: PG canonical, and
# "PG 不可用時…並在 statusline 標示 `mem:degraded`").
#
# ★WHY the breadcrumb, and not a probe. The obvious wiring is for the per-tool-call interoception
# hook to shell out to `bh .bh/scripts/sensors/memory-layer-state.py`. Measured 2026-08-13 on node-c:
# that costs 4.80s / 7.85s / 10.29s per call (rising), because the sensor determines the state by
# issuing a REAL search. So the obvious wiring would (a) stall a tool call for up to ten seconds and
# (b) answer "is PG overloaded?" by adding another query to the overloaded PG. Measured at the same
# moment: /dev/sdb1 (which holds BOTH $WORK_ROOT and the PG data dir) was running at an average
# queue depth of ~56, and the oldest D-state process was a postgres backend stuck 6.15h in
# rq_qos_wait -- while `bh.pg_alive` reported info/ok off a cheap psql check.
#
# The wrapper already HAS the answer for free: mem.py prints `search leg '<x>' degraded` on stderr,
# and $_bhm_stderr is already captured above. So every REAL search a seat runs leaves a breadcrumb;
# the hook reads a ~150-byte file. Zero added queries, and it is L0 truth (the search you actually
# ran) rather than an L1 re-probe of something else.
#
# ★Not written on the CLI-usage-error path ON PURPOSE. "You passed a flag mem.py does not have" is
# a statement about the caller, not about the memory layer. Writing `ok` there would be a green
# light produced by an unrelated event; writing `degraded` would be a red one. Neither is measured,
# so that path leaves the previous breadcrumb alone and the reader sees it age into `~` on its own.
MEMORY_LAYER_STATE="$WORK_ROOT/.bh/sentinel-state/memory-layer.state.json"
_bhm_record_layer_state() {
  # $1=state (ok|degraded|unavailable)  $2=degraded leg count  $3=rows returned (-1 = unknown)
  # $4=short machine reason
  local state="$1" legs="${2:-0}" rows="${3:--1}" reason="${4:-}"
  local tmp
  mkdir -p "$(dirname "$MEMORY_LAYER_STATE")" 2>/dev/null || true
  tmp="${MEMORY_LAYER_STATE}.$$.tmp"
  # No query text here on purpose: this file is read by a hook that injects into every context, and
  # a query can carry whatever the caller was searching for. State, counts and a fixed reason token
  # are all the statusline needs.
  printf '{"state":"%s","degraded_legs":%s,"rows":%s,"reason":"%s","at":%s,"iso":"%s","agent":"%s","source":"live-search"}\n' \
    "$state" "$legs" "$rows" "$reason" \
    "$(date +%s 2>/dev/null || echo 0)" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
    "$(printf '%s' "${_bhm_agent:-unknown}" | tr -cd 'A-Za-z0-9_-')" \
    > "$tmp" 2>/dev/null \
    && mv -f "$tmp" "$MEMORY_LAYER_STATE" 2>/dev/null || rm -f "$tmp" 2>/dev/null || true
}

# Non-search operations use the same own-seat login as search. A missing role,
# passfile or permission is a real prerequisite failure, not an owner fallback.
if [ "${1:-}" != "search" ]; then
  _bhm_agent="$(_bhm_resolve_agent 2>/dev/null || true)"
  _bh_pg_identity_cutover "$_bhm_agent" ""
fi

if [ "${1:-}" = "search" ]; then
  # Finch.BH.AgentIdentitySubstrateProductionPGWiring.20260718 identity/access parity repair (Shrike
  # diagnosis memory:47049, live-confirmed via memory-pg-identity-cutover-liveness.py finding #3): the
  # identity-cutover log write below happens BEFORE the search runs; a genuine BH_MEMORY_SEARCH_TIMEOUT
  # or backend failure used to `exit` on the two lines further down, BEFORE the access-log write near
  # the bottom of this branch was ever reached -- permanently orphaning one identity-log row with no
  # matching access-log row for that call (non-self-correcting; delta stays exactly 1 forever). Fix:
  # compute $query up front (was previously computed only in the success path) so both failure exits
  # below can ALSO write a matching access-log row recording the failure mode -- every identity write is
  # now unconditionally paired with an access write, by construction, regardless of which path is taken.
  query="${2:-}"
  # Finch.BH.MemorySearchOptInAnswerStateSurface (P-aster-20260725-memory-search-no-answer-contract Q1=A):
  # `bh memory search` has no "I found nothing" state -- a nonsense query returns the same shape of
  # confident-looking rows as a real one (memory:32766/38592), and RRF-fused rank scores are NOT a
  # calibrated confidence signal (memory:32769 already forbids loosening the strict ranker itself to fix
  # this). `--answer-state` is a purely ADDITIVE, opt-in flag: the candidate rows/order/LIMIT-membership
  # printed above are byte-identical whether or not this flag is passed; the ONLY difference is one extra
  # trailing line naming which of exactly three honest states this call landed in
  # (candidates_unverified / no_candidates / backend_failure). There is deliberately NO affirmative
  # "found_answer" state -- retrieval candidates are never proof of an answer, opt-in or not.
  _bhm_answer_state=false
  _bhm_search_args=()
  for _bhm_arg in "$@"; do
    if [ "$_bhm_arg" = "--answer-state" ]; then
      _bhm_answer_state=true
      continue
    fi
    _bhm_search_args+=("$_bhm_arg")
  done
  _bhm_agent="$(_bhm_resolve_agent 2>/dev/null || true)"
  [ -n "$_bhm_agent" ] || _bhm_agent="unknown"
  _bhm_correlation_id="$(_bhm_new_correlation_id)"
  # Run in this shell: a command substitution would lose the exported PGUSER.
  _bh_pg_identity_cutover "$_bhm_agent" "$_bhm_correlation_id"
  # Bound the search so it can never hang the caller (Finch.MemorySearchAccessRecordTimeout 2026-07-03).
  # Root cause (cProfile+EXPLAIN verified, correcting the earlier "record_memory_access" guess): mem.py's
  # trigram FALLBACK query (runs only when FTS underfills the limit) filters with
  # `GREATEST(similarity(title/content,...)) >= fuzzy`, and similarity()>=threshold does NOT use the GIN
  # trgm index -> a query FTS cannot satisfy seq-scans all ~15k rows (~0.4s x N ~= 4.5s, spiking >20s under
  # PG load). Making that query index-backed (% / %> operators + SET thresholds) is the real fix but is a
  # semantics-sensitive change to the shared skill-system-memory mem.py -> tracked as a follow-up. Until
  # then this timeout guarantees the wrapper is bounded (acceptance a) so a heartbeat search never hangs.
  SEARCH_TIMEOUT="${BH_MEMORY_SEARCH_TIMEOUT:-15}"
  set +e
  _bhm_stderr_tmp="$(mktemp)"
  output=$(timeout "$SEARCH_TIMEOUT" "$BH_PY" "$MEM_PY" "${_bhm_search_args[@]}" 2>"$_bhm_stderr_tmp")
  rc=$?
  set -e
  _bhm_stderr="$(cat "$_bhm_stderr_tmp" 2>/dev/null || true)"
  rm -f "$_bhm_stderr_tmp"
  [ -n "$_bhm_stderr" ] && printf '%s\n' "$_bhm_stderr" >&2
  if [ "$rc" -eq 124 ]; then
    printf 'BH_MEMORY_SEARCH_TIMEOUT after %ss — query too broad or PG under load; narrow the query or retry (results not returned this call).\n' "$SEARCH_TIMEOUT" >&2
    mkdir -p "$(dirname "$ACCESS_LOG")"
    printf '{"ts":"%s","action":"search-timeout","query":"%s","hit_count":null,"hit_ids":[],"agent":"%s","correlation_id":"%s","error":"BH_MEMORY_SEARCH_TIMEOUT after %ss"}\n' \
      "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
      "$(printf '%s' "$query" | tr '"' "'" | tr '\n' ' ' | head -c 200)" \
      "$(printf '%s' "$_bhm_agent" | tr '"' "'")" \
      "$_bhm_correlation_id" "$SEARCH_TIMEOUT" >> "$ACCESS_LOG" 2>/dev/null || true
    _bh_pg_identity_terminal "$_bhm_agent" "$_bhm_correlation_id" "$_bhm_identity_outcome" "timeout" \
      "BH_MEMORY_SEARCH_TIMEOUT after ${SEARCH_TIMEOUT}s"
    _bhm_record_layer_state unavailable 0 -1 "wrapper-timeout-${SEARCH_TIMEOUT}s"
    if $_bhm_answer_state; then
      printf '[answer-state: backend_failure] search could not complete (timeout after %ss) — this is an infrastructure failure, NOT "no answer"; retry when load clears.\n' "$SEARCH_TIMEOUT" >&2
    fi
    exit 124
  fi
  # Fail-loud on backend failure (Finch.BH.MemoryWrapperUndefinedOutput, Owl review). A non-timeout non-zero rc
  # with EMPTY output = mem.py died (PG connection / OOM under load / mem.py error on stderr above), NOT an empty
  # result set. Previously this fell through to `printf '%s\n' ""` → the caller saw silent empty output + a bare
  # non-zero exit ("empty output / undefined exit") and could misread it as "no memories". Name it explicitly.
  #
  # Finch.BH.IdentityCutoverFreshFailureRecurrenceContainment.20260726 (Aster route, memory:58116): this
  # branch used to fire identically for TWO different causes it never distinguished — a genuine backend
  # death (rc!=0, empty stdout, no recognizable stderr shape) AND argparse rejecting an unsupported flag
  # (e.g. `search "memory:X" --json` — `search` has no --json; argparse writes its usage banner to
  # STDERR, prints nothing to stdout, and exits 2). Both hit the same "empty stdout" test, so a caller
  # mistake got mislabeled BH_MEMORY_BACKEND_FAILED and told "retry when load clears" — advice that can
  # never fix a bad flag (live-reproduced: rc=2, empty stdout, stderr starts with "usage: mem.py" +
  # "error: unrecognized arguments", the exact shape of the two 2026-07-25T18:08:26/27Z memory:58082/84
  # search-failed rows). Distinguish by the one thing that actually differs: argparse's own stderr shape.
  case "$_bhm_stderr" in
    *"usage: mem.py"*"unrecognized arguments"*)
      printf 'BH_MEMORY_CLI_USAGE_ERROR rc=%s — mem.py rejected an unsupported flag/argument for this subcommand (see usage banner above). This is a CALLER invocation mistake, NOT a backend/infra failure — retrying will not help; fix the command (check `mem.py <subcommand> --help`).\n' "$rc" >&2
      mkdir -p "$(dirname "$ACCESS_LOG")"
      printf '{"ts":"%s","action":"search-failed","query":"%s","hit_count":null,"hit_ids":[],"agent":"%s","correlation_id":"%s","error":"BH_MEMORY_CLI_USAGE_ERROR rc=%s"}\n' \
        "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
        "$(printf '%s' "$query" | tr '"' "'" | tr '\n' ' ' | head -c 200)" \
        "$(printf '%s' "$_bhm_agent" | tr '"' "'")" \
        "$_bhm_correlation_id" "$rc" >> "$ACCESS_LOG" 2>/dev/null || true
      _bh_pg_identity_terminal "$_bhm_agent" "$_bhm_correlation_id" "$_bhm_identity_outcome" "cli-usage-error" \
        "BH_MEMORY_CLI_USAGE_ERROR rc=${rc}"
      if $_bhm_answer_state; then
        printf '[answer-state: backend_failure] search could not complete (CLI usage error, rc=%s) — this is a caller mistake, not "no answer"; fix the invocation, do not retry unchanged.\n' "$rc" >&2
      fi
      exit "$rc"
      ;;
  esac
  if [ "$rc" -ne 0 ] && [ -z "${output//[[:space:]]/}" ]; then
    printf 'BH_MEMORY_BACKEND_FAILED rc=%s — mem.py returned NO output (PG connection / OOM under load / mem.py error on stderr above). This is a BACKEND/ENVIRONMENT failure, NOT an empty result set — do NOT treat as "no memories found". Retry when load clears.\n' "$rc" >&2
    mkdir -p "$(dirname "$ACCESS_LOG")"
    printf '{"ts":"%s","action":"search-failed","query":"%s","hit_count":null,"hit_ids":[],"agent":"%s","correlation_id":"%s","error":"BH_MEMORY_BACKEND_FAILED rc=%s"}\n' \
      "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
      "$(printf '%s' "$query" | tr '"' "'" | tr '\n' ' ' | head -c 200)" \
      "$(printf '%s' "$_bhm_agent" | tr '"' "'")" \
      "$_bhm_correlation_id" "$rc" >> "$ACCESS_LOG" 2>/dev/null || true
    _bh_pg_identity_terminal "$_bhm_agent" "$_bhm_correlation_id" "$_bhm_identity_outcome" "backend-failure" \
      "BH_MEMORY_BACKEND_FAILED rc=${rc}"
    _bhm_record_layer_state unavailable 0 -1 "backend-failed-rc${rc}"
    if $_bhm_answer_state; then
      printf '[answer-state: backend_failure] search could not complete (backend rc=%s) — this is an infrastructure failure, NOT "no answer"; retry when load clears.\n' "$rc" >&2
    fi
    exit "$rc"
  fi
  printf '%s\n' "$output"
  # Human output is tabular, but --json emits one object whose rows are not leading numeric lines.
  # Parse only that opt-in mode; otherwise a successful JSON search incorrectly records zero hits.
  _bhm_json_output=false
  for _bhm_arg in "${_bhm_search_args[@]}"; do
    [ "$_bhm_arg" = "--json" ] && _bhm_json_output=true
  done
  if $_bhm_json_output && [ "$rc" -ne 0 ]; then
    # Failed JSON can carry pending-local evidence, not canonical rows.
    # Preserve its status and complete the correlated failure receipts below.
    hit_ids=""
    hit_count=0
  elif $_bhm_json_output; then
    _bhm_hit_fields=$(printf '%s\n' "$output" | "$BH_PY" -c '
import json, sys
data = json.load(sys.stdin)
rows = data["rows"]
if not isinstance(rows, list):
    raise ValueError("search rows is not a list")
ids = [str(row["id"]) for row in rows]
if any(not value.isdecimal() for value in ids):
    raise ValueError("search row id is not numeric")
print(",".join(ids), len(rows))
' 2>/dev/null) || {
      printf 'BH_MEMORY_SEARCH_OUTPUT_INVALID — JSON search rows could not be counted; refusing a false zero.\n' >&2
      _bhm_record_layer_state unavailable 0 -1 "invalid-search-output"
      exit 2
    }
    read -r hit_ids hit_count <<< "$_bhm_hit_fields"
    # Empty hits print a leading space; read strips it, so zero rows need explicit normalization.
    [ "$hit_count" = "0" ] || [ -n "$hit_count" ] || { hit_ids=""; hit_count=0; }
  else
    hit_ids=$(printf '%s\n' "$output" | awk 'NR>2 && $1 ~ /^[0-9]+$/ {printf "%s,",$1}' | sed 's/,$//')
    hit_count=$(printf '%s\n' "$output" | awk 'NR>2 && $1 ~ /^[0-9]+$/' | wc -l)
  fi
  # The search returned. Whether its recall was COMPLETE is a different question, and mem.py already
  # answered it on stderr (SK-MEM-012, one line per cancelled leg). Count them; 0 => ok.
  # ★This is the third state Finch measured on 2026-08-13 and the one that actually costs us: PG is
  # up, rc=0, and the "(no results)" printed when the surviving legs match nothing is byte-identical
  # to a healthy empty result. memory-first is enforced by counting CALLS, not recall -- so without
  # this line "我查過記憶了，沒有相關的" has two indistinguishable causes at the call site.
  # ★2026-08-27 fault 2 of 3. `grep -c ... || echo 0` runs BOTH when grep matches nothing: grep
  # prints "0" and exits 1, so `echo 0` fires too and the value is "0\n0". The //[!0-9]/ strip then
  # made it "00" — the trace showed the projection being called with the literal argument `00`.
  # It happened to compare false against -gt 0, so it never announced itself.
  #
  # ★2026-08-27 fault 4 — introduced by the FIRST repair of fault 2 and caught only by running the
  # wrapper for real. Dropping `|| echo 0` removed the extra "0" but also removed the only thing
  # neutralising grep's exit status. This file runs under `set -euo pipefail` (line 2; errexit was
  # restored at the `set -e` after the mem.py call), and grep -c exits 1 when the count is 0 — the
  # NORMAL, healthy case. Under pipefail the whole pipeline inherits that 1, the assignment inherits
  # the pipeline's status, and errexit killed the script HERE, ~75 lines above the access-log write.
  # Measured live before this line was rewritten: `bh memory search <q>` printed its results, exited
  # 1, and appended ZERO bytes to memory-access.jsonl (11,849,852 -> 11,849,852 across two runs) —
  # i.e. the fix for "the health field is never written" had turned into "the ROW is never written".
  # Same false-green family as the three faults above: the visible half (search output) still worked.
  #
  # The rewrite below is structurally immune to both shapes rather than merely avoiding them: awk has
  # ONE branch (no `||` second command that can also print), always prints exactly one integer, and
  # always exits 0 — so neither the count nor the exit status can be manufactured by a no-match.
  _bhm_degraded_legs="$(printf '%s\n' "$_bhm_stderr" | awk "/search leg '/ {n++} END {print n+0}")"
  _bhm_degraded_legs="${_bhm_degraded_legs//[!0-9]/}"
  : "${_bhm_degraded_legs:=0}"
  if [ "$_bhm_degraded_legs" -gt 0 ] 2>/dev/null; then
    _bhm_search_health="degraded"
  else
    _bhm_search_health="ok"
  fi
  # ★2026-08-27 fault 7 — Merlin's independent hermetic falsifier, and the one the six earlier faults
  # were hiding. Reproduced before this branch existed, with a stub mem.py that prints a partial but
  # perfectly parseable result table and then exits 3:
  #     wrapper rc=3, row persisted = {"action":"search",...,"search_health":"ok","degraded_legs":0}
  #     gate verdict = "PASS — agent=finch matched a prior search", exit 0 (a NORMAL pass, not a tag)
  # i.e. a search that DIED was durable evidence that memory-first happened. The reason is structural,
  # not a typo: the BH_MEMORY_BACKEND_FAILED branch ~65 lines above only fires when `$output` is EMPTY
  # (`[ "$rc" -ne 0 ] && [ -z "${output//[[:space:]]/}" ]`), so ANY nonzero rc that managed to emit one
  # byte of stdout falls through to this success path, where health was computed exclusively from
  # mem.py's SK-MEM-012 stderr lines and never once consulted `$rc`. Zero cancelled legs on a corpse
  # reads as "ok".
  #
  # ★The wrapper already KNEW. ~20 lines below, the identity-terminal call on this very path passes
  # "backend-failure" / "mem.py rc=${rc} with output". So the same block was writing "this call failed"
  # to the identity log and "search_health":"ok" to the log the GATE reads, in the same breath. This is
  # not new information arriving — it is information that was already computed being dropped on the
  # floor at the one consumer that enforces anything.
  #
  # ★WHY `action=search-failed` and not a new health value. memory-first-topic-gate.py states the
  # contract verbatim: "Only `action == "search"` records a search that COMPLETED. The two below are
  # written by the wrapper specifically to record that it did not." A nonzero rc means it did not
  # complete, so the honest row is the vocabulary that already exists (`search-failed`, alongside
  # `search-timeout`) — no new word, and the gate's existing HEALTH_NOT_COMPLETED ->
  # `failed-search-subject-fail-open` path picks it up with no gate change required for THIS field.
  # `search_health="not-completed"` is written too, as the gate's own typed name for the same state, so
  # the row stays truthful to a reader that looks at only one of the two fields (defence in depth: the
  # gate now fails closed on EITHER field alone — see its row_health()).
  #
  # ★hit_count/hit_ids are deliberately PRESERVED rather than nulled like the other failure rows. They
  # were really returned and really printed to the caller; destroying them would delete evidence to
  # make the row look tidy. Consequence, stated rather than discovered later: these rows now fall out
  # of memory-relevant-hit-consumption-scan.py, which filters `action != "search"` — correct, since
  # hits from a crashed query do not belong in a "did the seat consume what it retrieved" denominator.
  #
  # ★errexit safety (this file is `set -euo pipefail`, line 2, and fault 4 below was EXACTLY this
  # mistake): every line added here is either an `if` CONDITION — exempt from errexit by POSIX — or a
  # plain assignment, which always exits 0. No command substitution, no pipeline, nothing whose status
  # can escape onto the healthy path. Verified live on the rc=0 path, not just reasoned about.
  if [ "$rc" -ne 0 ]; then
    _bhm_search_action="search-failed"
    _bhm_search_health="not-completed"
    _bhm_row_error="BH_MEMORY_PARTIAL_OUTPUT rc=${rc}"
    printf 'BH_MEMORY_PARTIAL_OUTPUT rc=%s — mem.py printed output and then FAILED. The rows above are a PARTIAL result set from a search that did not complete; treat them as a fragment, NOT as "these are the memories that exist". Recorded as action=search-failed / search_health=not-completed, so it does NOT count as memory-first evidence. Re-run the search.\n' "$rc" >&2
  else
    _bhm_search_action="search"
    _bhm_row_error=""
  fi
  if [ "$rc" -ne 0 ]; then
    # The statusline breadcrumb must not say `ok` about a search whose backend just died mid-stream;
    # `unavailable` is the same value the timeout and empty-output backend-failure paths already write.
    _bhm_record_layer_state unavailable "$_bhm_degraded_legs" "${hit_count:-0}" "backend-failed-partial-rc${rc}"
  elif [ "$_bhm_degraded_legs" -gt 0 ] 2>/dev/null; then
    _bhm_record_layer_state degraded "$_bhm_degraded_legs" "${hit_count:-0}" "legs-cancelled"
  else
    _bhm_record_layer_state ok 0 "${hit_count:-0}" "all-legs-completed"
  fi
  # ★2026-08-27 — this is where a post-hoc rewrite of "the access log row just written" used to
  # live. It never worked, for three independent reasons, each on its own sufficient:
  #   (1) ORDER. The row it claimed to annotate is written ~65 lines BELOW, so it always rewrote the
  #       PREVIOUS command's row. Its own comment said "just written" and was false when written.
  #   (2) COUNT. It was invoked with the literal argument `00` (see fault 2 above).
  #   (3) ENCODING. memory-access.jsonl contains one invalid UTF-8 byte at offset ~10,141,508, so
  #       `open(path, encoding="utf-8").read()` raised UnicodeDecodeError on EVERY call. That was
  #       caught by a bare `except Exception: pass`, and again by `2>/dev/null || true`. Three
  #       swallows deep, so it produced no output, no rc, and no trace of ever having failed.
  # Measured consequence: 0 of 50,603 `action=search` rows carry health metadata — so
  # memory-first-topic-gate.py's `degraded-subject-fail-open` branch is STRUCTURALLY UNREACHABLE.
  # The gate built to tell "I searched and found nothing" apart from "my search was crippled"
  # cannot see the difference it exists for.
  # Health is now written INTO the row at write time (below), not patched into it afterwards.
  # BH.Memory.DreamAgentTagImpl.Finch.20260526 Phase 3 (Arthur Q4=A): annotate hits with dream:* tags
  if [ -n "$hit_ids" ] && ! $_bhm_json_output; then
    # display enrichment only — bound it (acceptance b) so a PG stall in the dream-tag lookup cannot block
    # the already-printed search result; failure/timeout is swallowed (|| true) and the result still stands.
    timeout 4 "$BH_PY" - "$hit_ids" <<'PY' 2>/dev/null || true
import sys, psycopg2
ids = [int(x) for x in sys.argv[1].split(",") if x.strip().isdigit()]
if not ids:
    sys.exit(0)
conn = psycopg2.connect(dbname="Work-memory", host="localhost", user="arthur0824hao")
cur = conn.cursor()
cur.execute(
    "SELECT id, dream_agent_tag, dream_agent_set_by, dream_agent_reason, dream_agent_merge_target_id "
    "FROM agent_memories WHERE id = ANY(%s) AND dream_agent_tag IS NOT NULL",
    (ids,),
)
rows = cur.fetchall()
conn.close()
if not rows:
    sys.exit(0)
print()
print(f"# Dream agent tags ({len(rows)}/{len(ids)} hits tagged)")
for r in rows:
    mid, tag, by, reason, mt = r
    line = f"  id={mid}  dream:{tag}  by={by}"
    if mt:
        line += f"  merge_target={mt}"
    print(line)
    if reason:
        snippet = reason[:140].replace("\n", " ")
        print(f"    reason: {snippet}")
PY
  fi
  if $_bhm_answer_state; then
    if [ "$rc" -ne 0 ]; then
      # Same three-state contract as the timeout / backend-failure / cli-usage exits above: a search
      # that did not complete is `backend_failure`, never `candidates_unverified`. Without this the
      # opt-in honesty flag would print the most reassuring of its three states about a failed call.
      printf '[answer-state: backend_failure] search did not complete (rc=%s, partial output) — the rows above are a FRAGMENT, not an answer and not "no answer"; retry.\n' "$rc" >&2
    elif [ "${hit_count:-0}" -eq 0 ]; then
      printf '[answer-state: no_candidates] no retrieval candidates matched this query — this does NOT by itself prove the information was never recorded; try rephrasing or bh memory-explain.\n'
    else
      printf '[answer-state: candidates_unverified] the %s row(s) above are RANKED RETRIEVAL CANDIDATES, not a verified answer — rank/relevance score is not a calibrated confidence signal (a query with no real answer can score as high as one that has one). Read them yourself before trusting any single row.\n' "$hit_count"
    fi
  fi
  mkdir -p "$(dirname "$ACCESS_LOG")"
  # ★Finch.BH.MemoryFirstNerveLayerTopicGateExecution.20260717 (Arthur P-finch-537 Q1=D, memory:42193):
  # tag each search row with the resolved caller identity ($_bhm_agent, already computed above for the
  # PGUSER cutover — same resolver, single call). This was a MINIMAL attribution fix scoped only to make
  # the (now removed) memory-first-topic-gate.py's own evidence inspectable (it must filter "this agent's searches" or an
  # 8-seat shared log makes the gate nearly always pass on someone ELSE's unrelated search) — it is NOT a
  # claim that Option C (attribution/consumer as its own initiative) was separately authorized; see that
  # gate script's module docstring.
  # `action` and the trailing `error` member are now VARIABLES, not literals: on a nonzero rc this is a
  # `search-failed` row (see fault 7 above). Building the optional member as a pre-quoted fragment keeps
  # a single printf with a single format string — a second printf would be a second place for the two
  # shapes to drift apart, which is how the row and the identity log came to disagree in the first place.
  _bhm_row_error_json=""
  if [ -n "${_bhm_row_error:-}" ]; then
    _bhm_row_error_json=",\"error\":\"${_bhm_row_error}\""
  fi
  printf '{"ts":"%s","action":"%s","query":"%s","hit_count":%s,"hit_ids":[%s],"agent":"%s","correlation_id":"%s","search_health":"%s","degraded_legs":%s%s}\n' \
    "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
    "${_bhm_search_action:-search}" \
    "$(printf '%s' "$query" | tr '"' "'" | tr '\n' ' ' | head -c 200)" \
    "${hit_count:-0}" \
    "$hit_ids" \
    "$(printf '%s' "$_bhm_agent" | tr '"' "'")" "$_bhm_correlation_id" \
    "${_bhm_search_health:-unknown}" "${_bhm_degraded_legs:-0}" \
    "$_bhm_row_error_json" >> "$ACCESS_LOG" 2>/dev/null || true
  if [ "$rc" -eq 0 ]; then
    _bh_pg_identity_terminal "$_bhm_agent" "$_bhm_correlation_id" "$_bhm_identity_outcome" "success"
  else
    _bh_pg_identity_terminal "$_bhm_agent" "$_bhm_correlation_id" "$_bhm_identity_outcome" "backend-failure" \
      "mem.py rc=${rc} with output"
  fi
  exit $rc
fi

# Owner-maintained verdict/dream fields are not a side effect of a seat store.
if [ "${1:-}" = "store" ]; then
  for arg in "$@"; do
    if [ "$arg" = "--hint" ]; then
      printf 'MEM_HINT_REQUIRES_OWNER\n' >&2
      exit 78
    fi
  done
  exec "$BH_PY" "$MEM_PY" "$@"
fi

# BH.Memory.DreamAgentTagImpl.Finch.20260526 Phase 2: agent-driven dream tag CLI
# Usage:
#   bh-memory.sh tag <id> <action> [--reason <text>] [--merge-target <id>] [--agent <name>]
#   bh-memory.sh tag-list [--action <action>] [--agent <name>] [--limit N]
#   bh-memory.sh tag-clear <id>
# action in {extract, delete, merge, promote, keep} per Finch-85 Q1=A (Arthur 2026-05-26)
if [ "${1:-}" = "tag" ] || [ "${1:-}" = "tag-list" ] || [ "${1:-}" = "tag-clear" ] || [ "${1:-}" = "tag-collate" ]; then
  exec "$BH_PY" "$WORK_ROOT/.bh/scripts/dream/dream-agent-tag.py" "$@"
fi

exec "$BH_PY" "$MEM_PY" "$@"
