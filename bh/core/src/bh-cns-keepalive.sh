#!/usr/bin/env bash
set -euo pipefail

WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
mode="${1:-once}"
state_dir="$WORK_ROOT/.bh/sentinel-state"
log_dir="$WORK_ROOT/.bh/sentinel-log"
# P-Finch (cron-liveness root-cause 2026-05-30): $PYTHON was never defined → the `once`-mode
# cron-dispatch line `if "$PYTHON" .../bh-cns-cron-dispatcher.py` ran an EMPTY command (rc 127),
# so the BH cron dispatcher never fired via the per-minute system cron — ALL registry crons went
# dark for ~30h (last_fire frozen 05-29 12:31). Define it so the dispatcher actually runs.
# (207-Q2 cron last_fire 黑洞 / 211 close-gate cron-fire evidence / Glia liveness-scale-verify all
#  depend on this.) ${PYTHON:-python3} handles both unset and set-but-empty.
#
# Woodpecker W-28 (2026-07-09): a bare `python3` fallback is BROKEN under cron. Cron's minimal env
# has no conda on PATH → `python3` resolves to /usr/bin/python3, which lacks psycopg2 → the PG probe
# below (`import psycopg2`) raised ImportError EVERY minute → 4,243 false P0 `work-memory-pg-5432-down`
# antigens (07-06 06:44Z→07-09, PG was healthy) that drowned the REAL 12:38 outage signal. Pin to the
# conda python that actually has psycopg2 (same prefix as the pg_ctl the DB runs under); an explicit
# $PYTHON still wins, and PATH python3 stays the last-resort fallback if the conda binary is gone.
_CONDA_PY="/datas/node-x/arthur0824hao/miniconda3/bin/python3"
if [ -n "${PYTHON:-}" ]; then :; elif [ -x "$_CONDA_PY" ]; then PYTHON="$_CONDA_PY"; else PYTHON="python3"; fi
# IR-shared-host-home-only (mem68459): cron reads no zshenv, so TMPDIR arrived unset and every
# mktemp/tempfile in the tree this spawns (dispatcher, hourly immune sweep, sensors) wrote into the
# shared host /tmp — node-c/node-x/node-x accumulated one /tmp/tmp.*/awaiting_arthur/test-* per run.
# Give the whole cron-spawned tree a home-local TMPDIR; an explicit TMPDIR already under $HOME wins.
case "${TMPDIR:-}" in
  "$HOME"/*) ;;
  *) TMPDIR="$HOME/.cache/tmp" ;;
esac
mkdir -p -m 700 "$TMPDIR" 2>/dev/null || true
export TMPDIR
mkdir -p "$state_dir" "$log_dir"

# 2026-10-02: the resident WAG tick loop (resident-loop / stop-resident / status modes, run_wag_tick,
# BH_CNS_DISABLE_RESIDENT_WAG) was removed with the WAG organ; the cron `once` mode is the only mode left.
# (The crontab still passes BH_CNS_DISABLE_RESIDENT_WAG=1 — nothing reads it any more; kept in the crontab
# line only because crontab-integrity-check matches that exact line.)

# --- session keepalive (Arthur 2026-07-01: live agents stay in dev_user; agent-WB is utility-only) ---
# guarded for set -euo pipefail: every command || true; call site uses `ensure_sessions || true`.
#
# Finch.BH.TmuxBootResurrectSingleWriter.20260726 (Shrike diagnosis .bh/evidence/shrike/
# node-x-manual-reboot-tmux-resurrect-diagnosis-20260726.md): this function used to bare-create
# agent-WB/dev_user itself, racing tmux-continuum's own plugin-load-triggered auto-restore with
# ZERO coordination — on the 2026-07-26 12:42 reboot this cron tick WON the race (PID 2270,
# `tmux new-session -d -s dev_user`, still the live server) and continuum's restore SKIPPED
# (its process-count heuristic false-positived on this very function's own has-session/
# new-session/kill-session/new-window flurry), throwing away a perfectly good 11:09 snapshot
# that had agent-WB/dev_user/exp_runner. This is now a thin caller into the single authoritative
# motor (tmux-boot-single-writer.sh restore) — atomic, locked, once-per-kernel-boot-id restore BEFORE
# any bare session creation, with a durable receipt — instead of a second independent writer.
# tmux 3.7 migration (2026-08-03, woodpecker): cron PATH resolves /usr/bin/tmux (3.2a) whose
# client protocol cannot talk to the 3.7 server (.bh/opt/tmux35) — the single-writer motor would
# be blind against a live 3.7 server AND would boot a segfault-prone 3.2a server after reboot.
# Pin the 3.7 binary for the whole keepalive→single-writer chain when it exists; explicit
# TMUX_BOOT_TMUX_BIN from the caller keeps precedence.
if [ -z "${TMUX_BOOT_TMUX_BIN:-}" ] && [ -x "$WORK_ROOT/.bh/opt/tmux35/bin/tmux" ]; then
  export TMUX_BOOT_TMUX_BIN="$WORK_ROOT/.bh/opt/tmux35/bin/tmux"
fi

# ★ Arthur 2026-09-03 in-channel (to woodpecker):「我們全面使用herdr喔 如果有tmux請移到herdr然後把所有tmux關了」
# → tmux is RETIRED as a seat/utility substrate on every bh.machine; herdr is the only seat substrate.
#   Declared by the tracked marker .bh/config/tmux-retired (its content is the authorization line);
#   BH_TMUX_RETIRED=1 is the per-run env override. This is the "separate, destructive step that needs its
#   own authorization" that tmux-boot-single-writer.sh's D-woodpecker-1 N4 note reserved. In retired mode
#   this motor neither restores nor saves tmux sessions; it only REPORTS a surviving tmux server, so the
#   absence of restore is visible in the cron log rather than silent (the same (b) danger that note names).
tmux_retired() {
  [ "${BH_TMUX_RETIRED:-0}" = "1" ] && return 0
  [ -f "$WORK_ROOT/.bh/config/tmux-retired" ]
}

ensure_sessions() {
  command -v tmux >/dev/null 2>&1 || return 0
  if tmux_retired; then
    local live_n
    live_n="$("${TMUX_BOOT_TMUX_BIN:-tmux}" list-sessions 2>/dev/null | wc -l | tr -d ' ')"
    printf '[%s] tmux-boot SKIPPED (tmux retired: .bh/config/tmux-retired — herdr is the only seat substrate) live_tmux_sessions=%s\n' \
      "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "${live_n:-0}"
    return 0
  fi
  bash "$WORK_ROOT/.bh/scripts/core/tmux-boot-single-writer.sh" restore >/dev/null 2>&1 || true
  return 0
}

case "$mode" in
  once|*)
    {
      printf 'BH_CNS_KEEPALIVE_COMPAT ts=%s mode=%s workbench=.bh\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$mode"
      ensure_sessions || true
      # Finch.BH.TmuxBootResurrectSingleWriter.20260726: tmux-continuum's autosave used to fire ONLY off a
      # tmux status-bar redraw of `#{continuum_status}` (add_resurrect_save_interpolation → status-right),
      # which tmux never evaluates for a detached/no-client server — 2026-07-26 evidence: autosave stopped
      # 11:09, only resumed ~8h later at 19:02 once a client re-attached, despite @continuum-save-interval=15.
      # This per-minute cron tick IS the missing timer: it drives continuum's own save script directly,
      # independent of any attached client. continuum_save.sh keeps its own interval+lock, so calling it
      # every minute is idempotent/safe — it no-ops when not yet due.
      tmux_retired || bash "$WORK_ROOT/.bh/scripts/core/tmux-boot-single-writer.sh" save-if-due >/dev/null 2>&1 || true
      # web-gateway persistent motor (Finch.WebGateway.ImmuneFalseGreenPersistentMotor.20260713, memory:36544):
      # ROOT CAUSE of the 2026-07-13 01:56 outage = cloudflared tunnel SIGTERM'd and NOTHING scheduled
      # gateway-keepalive.sh to restart it (post-dino4ur freeze left the tunnel unsupervised) → dead until
      # Shrike's manual canary. Piggyback the freeze-safe every-minute keepalive here (NO new sys.cron), same
      # pattern as the sensors below. The motor self-gates on active-site and is idempotent: find_tunnel_pid
      # detects the already-running tunnel (incl. the canary) → no-op, so it NEVER starts a 2nd tunnel; it
      # only relaunches when the tunnel is genuinely dead. Best-effort; must never block/fail keepalive.
      _gw_keepalive="$WORK_ROOT/.bh/modules/web-gateway/gateway-keepalive.sh"
      if [ -x "$_gw_keepalive" ]; then
        bash "$_gw_keepalive" >/dev/null 2>&1 && _gwrc=0 || _gwrc=$?
        printf '[%s] web-gateway-keepalive rc=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$_gwrc"
      fi
      # BH-CNS cron dispatcher: reads registry, dispatches due jobs
      if "$PYTHON" "$WORK_ROOT/.bh/scripts/core/bh-cns-cron-dispatcher.py" 2>/dev/null; then
        printf '[%s] OK cron-dispatch\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
      else
        printf '[%s] WARN cron-dispatch-failed\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
      fi
    } >> "$log_dir/bh-cns-keepalive.log" 2>&1
    # finch 2026-07-06 (Finch.BH.Memory.PrimaryPortMismatch): keepalive used to print COMPAT ok UNCONDITIONALLY →
    # false-health while the primary Work-memory PG (localhost:5432) was dead ~4h and NOBODY detected it (memory-first
    # broke half a day). Now REALLY probe 5432 with SELECT 1: COMPAT reflects it + a durable DOWN marker + a log
    # antigen line make the outage VISIBLE. Marker cleared on recovery. connect_timeout so a dead PG can't hang keepalive.
    _pg="pg=DOWN"
    # mem68464: probe THIS host's own Work-memory PG (lib/workmem_pg.py), not the <IP>:5432 node-c forward.
    if "$PYTHON" -c "import sys, psycopg2
sys.path.insert(0, '$WORK_ROOT/.bh/scripts/lib'); from workmem_pg import connect_kwargs
c=psycopg2.connect(**connect_kwargs(connect_timeout=5))
cur=c.cursor(); cur.execute('SELECT 1'); cur.fetchone(); c.close()" 2>/dev/null; then
      _pg="pg=ok"
      rm -f "$WORK_ROOT/.bh/sentinel-state/work-memory-pg-down.marker" 2>/dev/null || true
    else
      printf '{"ts":"%s","severity":"P0","antigen":"work-memory-pg-5432-down","detail":"keepalive SELECT 1 on localhost:5432 Work-memory FAILED — primary memory DB down"}\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" >> "$log_dir/bh-cns-keepalive.log"
      printf 'work-memory-pg-5432-down since %s (keepalive SELECT 1 failed)\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" > "$WORK_ROOT/.bh/sentinel-state/work-memory-pg-down.marker" 2>/dev/null || true
    fi
    printf 'BH_CNS_KEEPALIVE_COMPAT %s mode=%s workbench=.bh %s\n' "$([ "$_pg" = "pg=ok" ] && echo ok || echo DEGRADED)" "$mode" "$_pg"
    # (The W-27 routed-urgent-ack tracker piggybacked here; it read the retired inbox and is gone with it,
    # mem68374 — the lesson lives in comms-discipline retired-channels.md §2.6.) Skipped if PG down.
    if [ "$_pg" = "pg=ok" ]; then
      # W-28 Q1(2) antigen-storm-detector (Finch.BH.W28.StormDetector): piggyback, no new cron under freeze.
      # Read-only on logs; self-throttled (10min) + dedup; fires a storm event (incident-log)
      # only when same-name antigen exceeds the per-hour threshold. Best-effort; never blocks keepalive.
      "$PYTHON" "$WORK_ROOT/.bh/scripts/sensors/antigen-storm-detector.py" >/dev/null 2>&1 || true
    fi
    ;;
esac
