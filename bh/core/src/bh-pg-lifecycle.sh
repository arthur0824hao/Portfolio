#!/usr/bin/env bash
# bh-pg-lifecycle.sh — canonical PostgreSQL lifecycle nerve (start/stop/restart/status).
#
# Replaces bare `pg_ctl` canary invocations (Aster 2026-07-15 one-shot restart) with a registered,
# safety-gated nerve. Encodes two lessons from the 2026-07-15 node-x→node-c migration + the reboot shmem
# storm (mem40294):
#   1. ★DOUBLE-POSTMASTER GUARD. $PGDATA lives on shared NFS (node-c /dev/sdb1, node-x mounts it). Starting a
#      second postmaster against a data dir already held by a LIVE postmaster (this host OR the other) corrupts
#      the database. `start`/`restart` REFUSE if postmaster.pid names a live process, and say which host.
#   2. RemoveIPC/mmap: postgresql.conf already sets dynamic_shared_memory_type=mmap (Aster fix) so a
#      session-less uid is not vulnerable to systemd RemoveIPC deleting /dev/shm segments. `status` reports it.
set -uo pipefail

PGCTL="${BH_PGCTL:-/datas/node-x/arthur0824hao/miniconda3/bin/pg_ctl}"
PSQL="${BH_PSQL:-/datas/node-x/arthur0824hao/miniconda3/bin/psql}"
DATADIR="${BH_PGDATA:-/datas/node-x/arthur0824hao/postgresql}"
PGPORT="${BH_PGPORT:-5432}"
PGUSER="${BH_PGUSER:-arthur0824hao}"
LOGDIR="${BH_PG_LOGDIR:-<WORK_ROOT>/note}"
PIDFILE="$DATADIR/postmaster.pid"
HOST="$(hostname)"

_pid_from_file() { [ -f "$PIDFILE" ] && head -1 "$PIDFILE" 2>/dev/null || true; }

# Is a postmaster ALIVE holding this data dir? Prints "local <pid>" / "remote <pid>@<host>" / "" (none).
_holder() {
  local pid; pid="$(_pid_from_file)"
  [ -z "$pid" ] && { echo ""; return; }
  # postmaster.pid line 8 (v10+) carries the listening host; but the authoritative check is: is the PID a live
  # postgres on THIS host? If the pidfile exists but the PID is not a local postgres, it may be a live postmaster
  # on the OTHER host (shared NFS pidfile) — treat as remote-held (refuse), the safe default.
  if ps -p "$pid" -o comm= 2>/dev/null | grep -q postgres; then
    echo "local $pid"
  elif kill -0 "$pid" 2>/dev/null; then
    echo "local $pid"   # live PID, not-clearly-postgres → still refuse locally
  else
    # PID not alive on this host. Either stale, or a live postmaster on the other host (its PID space).
    # Probe the port: if something answers on 5432, a postmaster is up somewhere → remote-held.
    if "$PSQL" -h <IP> -p "$PGPORT" -U "$PGUSER" -d template1 -tAc "SELECT 1" >/dev/null 2>&1; then
      echo "remote $pid@other-host(port $PGPORT answers)"
    else
      echo ""   # stale pidfile, no live postmaster → safe to start
    fi
  fi
}

_ready() { "$PSQL" -h <IP> -p "$PGPORT" -U "$PGUSER" -d template1 -tAc "SELECT 1" >/dev/null 2>&1; }

cmd_status() {
  local holder; holder="$(_holder)"
  local dsm=""; _ready && dsm="$("$PSQL" -h <IP> -p "$PGPORT" -U "$PGUSER" -d template1 -tAc "SHOW dynamic_shared_memory_type" 2>/dev/null | tr -d '[:space:]')"
  if _ready; then
    echo "PG: UP  host=$HOST port=$PGPORT dsm=$dsm holder=[$holder] SELECT1=ok"
    return 0
  else
    echo "PG: DOWN host=$HOST port=$PGPORT holder=[$holder] (SELECT1 fail)"
    return 1
  fi
}

cmd_reconcile_socket() {
  "${BH_PG_GUARD_PYTHON:-python3}" \
    "$(dirname "${BASH_SOURCE[0]}")/../lib/pg_socket_guard.py" \
    --data-dir "$DATADIR" --port "$PGPORT" "$@"
}

cmd_start() {
  if _ready; then echo "PG already UP (SELECT1 ok) — no-op"; return 0; fi
  cmd_reconcile_socket
  local reconcile_rc=$?
  # Other clusters and custom test data dirs keep their existing lifecycle semantics.
  if [ "$reconcile_rc" -ne 0 ] && [ "$reconcile_rc" -ne 78 ]; then return "$reconcile_rc"; fi
  local holder; holder="$(_holder)"
  if [ -n "$holder" ]; then
    echo "REFUSE start: postmaster.pid held by [$holder]. Starting a 2nd postmaster on shared \$PGDATA corrupts the DB." >&2
    echo "  → if remote: stop it there first (ssh <host> pg_ctl -D $DATADIR stop -m fast); if stale: remove $PIDFILE after confirming no live postmaster." >&2
    return 3
  fi
  local log="$LOGDIR/pg-$HOST-$(cmd_ts).log"
  echo "starting PG (host=$HOST, log=$log) …"
  # ★TIMEOUT-DECOUPLE (Shrike.BH.MinunPgLifecycleCrashRecoveryNoTimeout.20260802): a caller-side
  # signal-bearing `timeout N bh pg-lifecycle start` must never smart-shutdown a still-recovering
  # postmaster. `setsid` moves pg_ctl (and the postmaster it forks) into a NEW process group/session
  # before the recovery wait begins, so a SIGTERM an external timeout sends to *our* process group
  # never reaches pg_ctl/postgres. Callers that need a bound should poll `wait-ready` (below)
  # instead of wrapping this call in an external timeout.
  # BH_PG_FORCE_NO_SETSID=1 exists only so the negative PAT can prove the un-decoupled path is the
  # one that regresses (known-positive mutant); production must never set it.
  #
  # ★WAIT BUDGET (Woodpecker, 2026-08-13 incident — see the RECOVERING block below for the autopsy):
  # the previous hard-coded `-t 60` was 40% of what one observed crash recovery actually needed.
  # It is now a named knob so the budget can be raised without re-editing the call site, and so a
  # PAT can drive a deliberately-too-small budget as a control.
  local wait_sec="${PG_START_WAIT_SEC:-300}"
  case "$wait_sec" in ''|*[!0-9]*) wait_sec=300;; esac
  if [ "${BH_PG_FORCE_NO_SETSID:-0}" != "1" ] && command -v setsid >/dev/null 2>&1; then
    BH_ROUTED=1 setsid "$PGCTL" -D "$DATADIR" -l "$log" -w -t "$wait_sec" start </dev/null
  else
    echo "warn: setsid not available/disabled — external timeout wrapping this call can still reach the postmaster" >&2
    BH_ROUTED=1 "$PGCTL" -D "$DATADIR" -l "$log" -w -t "$wait_sec" start </dev/null
  fi
  local rc=$?
  if [ $rc -eq 0 ] && _ready; then
    _fire_on_ready_hook
    cmd_status
    return 0
  fi

  # ★"NOT READY YET" IS NOT "FAILED TO START" — IT NEEDS ITS OWN NAME.
  # (Woodpecker.BH.PgStartRecoveringIsNotFailure.20260813; incident 2026-08-13 20:10–20:13, node-c.)
  #
  # What happened: crash recovery spent 150s on `syncing data directory (fsync)` before redo even
  # began. `pg_ctl -w -t 60` gave up at 60s and returned non-zero — so this function reported
  # "start rc=1" while the postmaster it had just started was alive and recovering correctly.
  # `pg-boot-autostart.sh` read that as failure and retried; attempt 2 then hit the (correct)
  # double-postmaster REFUSE — because the pid it was refusing was OUR OWN recovering child.
  # ★The retry loop's first attempt manufactured the condition that made every later attempt
  # structurally incapable of succeeding, and the run ended in `fail-loud` ~100s before recovery
  # would have finished. PG stayed down for ~3h and memory-first (IRON RULE 1) was fleet-wide
  # unavailable for that whole window.
  #
  # The file already knew that an EXTERNAL timeout must not kill a recovering postmaster (the
  # setsid block above). The gap was that its OWN budget still turned "not finished yet" into a
  # failure VERDICT. Decoupling the kill without decoupling the verdict is half a defence.
  #
  # So: before reporting failure, ask whether a live postmaster owns $PGDATA. If one does, this is
  # a THIRD, NAMED state — not success (nothing can connect yet) and not failure (nothing is wrong).
  # Callers must poll `wait-ready`, never re-issue `start` (which can only ever hit REFUSE).
  local holder_now; holder_now="$(_holder)"
  if [ -n "$holder_now" ]; then
    echo "PG: RECOVERING host=$HOST holder=[$holder_now] — postmaster is ALIVE and still replaying;" >&2
    echo "  pg_ctl stopped waiting after ${wait_sec}s, which is a budget verdict, NOT a failure." >&2
    echo "  → DO NOT re-issue 'start' (it can only hit the double-postmaster REFUSE, by design)." >&2
    echo "  → poll instead:  bh pg-lifecycle wait-ready <seconds>" >&2
    echo "  → raise the budget for next time with PG_START_WAIT_SEC=<seconds>." >&2
    echo "recovering; tail log:" >&2; tail -8 "$log" 2>&1 >&2
    return 4
  fi

  echo "start rc=$rc (no postmaster holds \$PGDATA — this IS a genuine start failure); tail log:" >&2
  tail -8 "$log" 2>&1 >&2; return "${rc:-1}"
}

# ★AUTOMATIC PG-READY COUPLING (Shrike.BH.MinunPgHeartbeatTunnelResilience.20260802): fire an
# operator-configured hook (e.g. refresh the RunPod reverse DB tunnel) the moment PG becomes ready
# again. Runs detached/backgrounded so a slow or failing hook never blocks or fails the lifecycle
# command itself, and it never touches any PID other than the hook's own — existing GPU/train
# worker PIDs are untouched by this function or by cmd_start/cmd_stop/cmd_restart above.
_fire_on_ready_hook() {
  local hook="${BH_PG_ON_READY_HOOK:-}"
  [ -z "$hook" ] && return 0
  local hooklog="$LOGDIR/pg-on-ready-hook-$HOST.log"
  echo "PG ready — firing on-ready hook (log=$hooklog): $hook"
  ( eval "$hook" ) </dev/null >>"$hooklog" 2>&1 &
  disown 2>/dev/null || true
}

# ★BOUNDED READINESS OBSERVATION, DECOUPLED FROM THE LIFECYCLE HOLDER
# (Shrike.BH.MinunPgLifecycleCrashRecoveryNoTimeout.20260802): callers that want a bound on "how
# long to wait for recovery" must poll THIS — a read-only loop over `_ready` — instead of wrapping
# `start`/`restart` in an external signal-bearing `timeout`. This never touches pg_ctl/postgres, so
# it can never translate an elapsed budget into an unwanted stop/smart-shutdown of a still-recovering
# postmaster; it only reports and (on success) fires the same on-ready hook as `start`.
cmd_wait_ready() {
  local budget="${1:-${BH_PG_WAIT_READY_SECONDS:-60}}"
  local interval="${BH_PG_WAIT_READY_INTERVAL:-2}"
  local waited=0
  while ! _ready; do
    if [ "$waited" -ge "$budget" ]; then
      echo "PG: wait-ready timed out after ${budget}s (host=$HOST) — the durable supervised lifecycle holder may still be recovering; this poll does not stop or signal it." >&2
      return 1
    fi
    sleep "$interval"
    waited=$((waited + interval))
  done
  echo "PG: ready after ${waited}s (host=$HOST)"
  _fire_on_ready_hook
  return 0
}

# ★FAIL-CLOSED GATE FOR TERMINAL/NEXT-CLAIM WRITES (Shrike.BH.MinunPgHeartbeatTunnelResilience.20260802):
# callers that must not write (e.g. terminal-state or next-claim writes) while the DB is unavailable
# should gate on this instead of assuming readiness.
cmd_require_ready() {
  if _ready; then echo "PG: ready (gate open, host=$HOST)"; return 0; fi
  echo "PG: NOT ready — fail closed: refusing terminal/next-claim write (host=$HOST)" >&2
  return 3
}

cmd_stop() {
  if ! _ready && [ -z "$(_holder)" ]; then echo "PG already DOWN — no-op"; return 0; fi
  local holder; holder="$(_holder)"
  case "$holder" in
    remote*) echo "REFUSE stop: postmaster is [$holder] — run stop ON that host, not here." >&2; return 3;;
  esac
  echo "stopping PG (host=$HOST, -m fast) …"
  BH_ROUTED=1 "$PGCTL" -D "$DATADIR" stop -m fast -t 40
}

cmd_restart() {
  cmd_stop || { echo "restart aborted: stop failed" >&2; return $?; }
  sleep 2
  cmd_start
}

# Date.now-free timestamp for the log filename (callers may set BH_PG_TS).
cmd_ts() { echo "${BH_PG_TS:-$(date +%Y%m%d-%H%M%S 2>/dev/null || echo now)}"; }

case "${1:-status}" in
  status) cmd_status;;
  start) cmd_start;;
  stop) cmd_stop;;
  restart) cmd_restart;;
  wait-ready) shift; cmd_wait_ready "$@";;
  require-ready) cmd_require_ready;;
  reconcile-socket) shift; cmd_reconcile_socket "$@";;
  -h|--help) echo "Usage: bh pg-lifecycle {status|start|stop|restart|wait-ready [seconds]|require-ready|reconcile-socket [--dry-run|--self-test]}  (safety: double-postmaster guard on shared NFS \$PGDATA; start decouples via setsid so external timeouts cannot smart-shutdown a recovering postmaster; BH_PG_ON_READY_HOOK fires once PG is ready)";;
  *) echo "ERROR: unknown subcommand '$1' (status|start|stop|restart|wait-ready|require-ready|reconcile-socket)" >&2; exit 2;;
esac
