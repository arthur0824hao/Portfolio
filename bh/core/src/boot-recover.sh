#!/usr/bin/env bash
# boot-recover — one-command bring-up of the BH services that do NOT survive a machine reboot.
#
# Origin: 2026-07-10 node-x triple-reboot (02:25/02:43/03:28, GPU maintenance). A machine reboot takes down
# every service not started by crontab/systemd — WB backend, WAG standalone loop, cloudflared tunnel — and
# I had to restart the three by hand (bh bare workbench-start / wag-standalone-restart / gateway-keepalive).
# This nerve 固化s that manual recovery into one idempotent command (mem34777). It is the mechanism-agnostic
# PAYLOAD that woodpecker-36's chosen boot-persistence mechanism (systemd user unit vs crontab @reboot +
# guard-cron vs runbook) will invoke — building it now is not blocked on that A/B/C decision.
#
# Idempotent: each service is check-then-act (only started if actually down); safe to run when all are up.
# Read-only when everything is healthy. Owner: Finch (BH/Workbench/WAG).
#
# Services × owner PAT (each reboot-fragile service has an owner-owned kill→recover→verify PAT):
#   wb_backend / wag_loop / dream_loop / tunnel → BH-owned (Finch) → `bh host-service-persistence-pat [--service wb|wag|tunnel]`
#   ep_tunnel                       → EP-owned (Project-shared per mem40654/55625; Lark=routing seat)  → EP repo scripts/ep_tunnel_recover_pat.sh (RECOVER_CMD=ep|boot;
#                                     verified 2026-07-10 both paths: kill node-x ssh -fN -R 15442 → recover → node-c:15442 live)
# Ownership stays split: BH PAT covers the 3 BH services (local kill-sim); EP PAT covers the cross-machine tunnel
# (killing node-x's ssh proc is EP domain). boot-recover is the shared entry; the PATs stay per-owner.
#
# Usage: bh boot-recover [--dry-run] [--json]
set -uo pipefail
WORK="${WORK_ROOT:-$HOME/Work}"
DRY=0; JSON=0
for a in "$@"; do case "$a" in --dry-run) DRY=1;; --json) JSON=1;; esac; done

_port_up() { ss -ltnH "sport = :$1" 2>/dev/null | grep -q "$1"; }
_proc_up() { pgrep -f "$1" >/dev/null 2>&1; }

declare -A RESULT
_do() { # name  is_up_test  start_cmd  verify_test
  local name="$1" up="$2" start="$3" verify="$4"
  if eval "$up"; then RESULT[$name]="already-up"; return; fi
  if [ "$DRY" = 1 ]; then RESULT[$name]="DOWN→would-start"; return; fi
  eval "$start" >/dev/null 2>&1 || true
  sleep 2
  if eval "$verify"; then RESULT[$name]="recovered"; else RESULT[$name]="START-FAILED"; fi
}

# 0. tmux session restore — Finch.BH.TmuxBootResurrectSingleWriter.20260726: the single authoritative,
# locked, once-per-kernel-boot-id tmux-continuum/resurrect restore (durable receipt at
# .bh/sentinel-log/tmux-boot-single-writer.jsonl). Runs FIRST (before any other service) so the
# host-switch/manual boot-recover path converges on the exact same motor cron's per-minute
# ensure_sessions() calls — no second independent tmux-session writer. Idempotent: no-op if this
# boot's restore already ran (same kernel boot_id); safe to call from both entry points.
if [ "$DRY" = 1 ]; then
  RESULT[tmux_restore]="would-run: tmux-boot-single-writer.sh restore"
else
  if bash "$WORK/.bh/scripts/core/tmux-boot-single-writer.sh" restore >/dev/null 2>&1; then
    RESULT[tmux_restore]="ok"
  else
    RESULT[tmux_restore]="tmux-restore-failed(non-fatal;see .bh/sentinel-log/tmux-boot-single-writer.jsonl)"
  fi
fi

# 0b. system-crontab sanctioned entries (bh-cns-keepalive + workmem-pg-guard) — service-policy.yaml is
# explicit these are the ONLY two lines system crontab is allowed to hold, and bh-cns-keepalive is the
# sole sanctioned driver of the whole cron dispatcher (mem31241) — i.e. this is itself boot-persistence
# infrastructure, at least as reboot-fragile as WB/WAG/tunnel below, yet this step never existed here.
# Recurrence evidence it needs to be here: 2026-07-13 original wipe (mem36578/36623, crontab-integrity-check
# was built specifically as the recurrence-guard), 2026-07-17 workmem-pg-guard-only wipe on a host switch
# (Finch.Workbench.PlusleWorkmemPgGuardCronRepair.20260717), 2026-07-29 Raven manual reinstall+PAT
# (.bh/evidence/raven/node-c-crontab-registry-reinstall-20260729.md), then WIPED again within <24h
# (ADV-20260730T025938Z-1e0e25ea) — each prior fix was a one-off human run, never wired into the one script
# that is specifically the reboot-recovery entrypoint. Runs FIRST alongside tmux_restore (before any service
# that itself depends on the dispatcher). Read-only probe first; --apply only fires (and only ADDS whichever
# of the two canonical lines is missing — never touches/removes any other crontab line) when the probe is
# not already clean, matching crontab-integrity-check.py's own no-auto-mutate-unless-broken contract.
if [ "$DRY" = 1 ]; then
  if "$WORK/.bh/scripts/sensors/crontab-integrity-check.py" >/dev/null 2>&1; then
    RESULT[crontab_integrity]="already-up"
  else
    RESULT[crontab_integrity]="DOWN→would-apply"
  fi
else
  if "$WORK/.bh/scripts/sensors/crontab-integrity-check.py" >/dev/null 2>&1; then
    RESULT[crontab_integrity]="already-up"
  elif "$WORK/.bh/scripts/sensors/crontab-integrity-check.py" --apply >/dev/null 2>&1 \
      && "$WORK/.bh/scripts/sensors/crontab-integrity-check.py" >/dev/null 2>&1; then
    RESULT[crontab_integrity]="recovered"
  else
    RESULT[crontab_integrity]="START-FAILED"
  fi
fi

# 1. WB backend (:8766) — workbench-start.sh is itself idempotent ("already up" guard) but we gate to avoid noise.
_do wb_backend '_port_up 8766' \
  "bash '$WORK/.bh/scripts/workbench-start.sh'" '_port_up 8766'

# 2. WAG dedicated local Thread driver. Never repair unknown/foreign/stopped receipts,
# blocked controls, or other hosts. Recovery uses the registered motor and Arthur 68484 only.
_wag_driver_state() {
  WORK_ROOT="$WORK" bh wag-control status --json 2>/dev/null |
    jq -r 'if .ok == true and .auto == true and .control_host_authorized == true and
      .prime_policy_state == "authorized" and ((.resume_after_ts // 0) <= now)
      then (.driver.state // "unknown") else "blocked-or-untrusted" end'
}
_wag_driver_up() { [ "$(_wag_driver_state)" = up ]; }
case "$(_wag_driver_state)" in
  up) RESULT[wag_loop]="already-up" ;;
  down) _do wag_loop "_wag_driver_up" \
    "WORK_ROOT='$WORK' bh wag-standalone-restart --reason 'Arthur memory 68484: recover verified-down supervised local Thread driver'" \
    "_wag_driver_up" ;;
  *) RESULT[wag_loop]="owner-review:no-unattended-restart" ;;
esac

# 3. dream-standalone-loop — memory-dream metabolism cycle (soft-delete reversible, Finch-211 Arthur OK). Killed
# by the 2026-07-09 node-x reboot, sat down 13h unnoticed (Woodpecker W-36 boot-persistence gap instance #1,
# Arthur asked「有多久沒 dream」). Detached launch (setsid → survives session death); flock inside prevents double-run.
_do dream_loop "_proc_up 'dream-standalone-loop.sh'" \
  "setsid nohup env WORK_ROOT='$WORK' BH_ROUTED=1 bash '$WORK/.bh/scripts/dream/dream-standalone-loop.sh' >> '$WORK/.bh/sentinel-log/dream-standalone-loop.out' 2>&1 < /dev/null &" \
  "_proc_up 'dream-standalone-loop.sh'"

# 4. cloudflared tunnel — public <PRIVATE_HOST> exposure. gateway-keepalive.sh is idempotent (F2).
_do tunnel "_proc_up 'cloudflared.*tunnel.*run'" \
  "bash '$WORK/.bh/modules/web-gateway/gateway-keepalive.sh'" "_proc_up 'cloudflared.*tunnel.*run'"

# 5. EP cross-machine reverse DB tunnels — EP-owned (Project-shared per mem40654/55625; Lark=routing seat). `ep tunnel-recover` is idempotent (apply-by-default,
# no-op when up); it self-scopes (skips paid runpod / local db-host / no-port node). Single boot-recover entry
# recovers ALL owners' reboot-fragile services (W36 + Lark 2026-07-10 option A). NON-FATAL to boot-recover's
# exit: BH services are the boot-recover contract; EP tunnel is a hook — its failure is reported (so a cron/PAT
# sees it) but does not fail BH recovery (different owner; Lark has her own EP tunnel PAT).
if [ "$DRY" = 1 ]; then
  RESULT[ep_tunnel]="would-run: ep tunnel-recover"
elif [ -d "$WORK/Project/ExperimentPipeline" ]; then
  if ( cd "$WORK/Project/ExperimentPipeline" && python -m ep.cli.ep tunnel-recover --json >/dev/null 2>&1 ); then
    RESULT[ep_tunnel]="ok"
  else
    RESULT[ep_tunnel]="ep-recover-failed(non-fatal;see ep logs)"
  fi
else
  RESULT[ep_tunnel]="skip(no EP dir)"
fi

# 5b. Explicit paid-runpod tunnel lane (Finch.BHCron.EPTunnelRecoverExplicitRunpodSupervisor.20260717;
# Lark commit c324c9c, Shrike route memory:43448/43453). The blanket call in step 5 above ALWAYS skips paid
# runpod workers by design (safety boundary — a periodic sweep must not silently touch billed infra). That
# safety boundary also meant runpod-1's DB tunnel had NO periodic supervisor at all: recover_worker_db_tunnels
# only actually attempts a paid worker when explicitly named via --nodes (Lark's fix). This step adds that
# explicit lane for runpod-1 ONLY — the blanket sweep above is untouched and still skips it. Same non-destructive
# mechanism as step 5 (_setup_db_tunnel rebuilds only the local SSH reverse-forward; own docstring: "no pkill";
# zero RunPod provider API calls, zero pod lifecycle touch). Extend EP_TUNNEL_EXPLICIT_NODES below (not a
# generic allowlist file) if a second paid worker ever needs this lane — one entry today, no premature config
# surface for a lane that has exactly one member.
EP_TUNNEL_EXPLICIT_NODES=(runpod-1)
if [ "$DRY" = 1 ]; then
  RESULT[ep_tunnel_explicit]="would-run: ep tunnel-recover --nodes ${EP_TUNNEL_EXPLICIT_NODES[*]}"
elif [ -d "$WORK/Project/ExperimentPipeline" ]; then
  if ( cd "$WORK/Project/ExperimentPipeline" && python -m ep.cli.ep tunnel-recover --nodes "${EP_TUNNEL_EXPLICIT_NODES[@]}" --json >/dev/null 2>&1 ); then
    RESULT[ep_tunnel_explicit]="ok"
  else
    RESULT[ep_tunnel_explicit]="ep-recover-failed(non-fatal;see ep logs)"
  fi
else
  RESULT[ep_tunnel_explicit]="skip(no EP dir)"
fi

# 6. EP worker runners (node-c/node-x) — EP body is Project-shared (mem40654/55625). Added per Arthur
# direct order 2026-07-22 23:22 (「不是弄了一個系統cron拉bh嗎 bh.cron再拉其他的阿」), after the 14:46 node-c
# reboot left BOTH workers OFFLINE ~8h with no boot-time supervisor (WB/WAG/PG all auto-recovered; the
# runners were the only manual survivor-step left — Woodpecker.Infra.MinunSecondRebootAutopsyAndWorkerRecovery.20260722).
# Gate: DB heartbeat age via the node-c-local 15442 tunnel (worker_heartbeats.last_seen) — only a worker
# genuinely stale >600s is restarted through the canonical EP CLI; a fresh fleet makes this step read-only.
# Non-fatal to BH recovery (same contract as step 5: different body, reported not fatal). Known gap
# (Raven carrier): on a tmux-serverless host (node-x right after ITS reboot) the EP CLI's
# `tmux new-session -d` client can hang → CLI reports "SSH timeout" even when bring-up partially
# succeeded — the restart attempt is still correct; it just may need the next tick to converge.
EP_WORKER_NODES=(node-c node-x)
# Absolute binaries: the cron path (bh-cns-keepalive → dispatcher → here) runs with a minimal PATH that
# has neither psql nor the miniconda python — bare names made _hb_age fail on the 15:50Z first tick,
# which the age-default then misread as "stale 999999s" and tried to restart two HEALTHY workers.
# Fail-closed the right way around: an unqueryable age means "unknown", and unknown = SKIP (never
# restart on missing evidence); only a positively-measured stale age may trigger a restart.
_MINICONDA_BIN="/datas/node-x/arthur0824hao/miniconda3/bin"
_PSQL="$_MINICONDA_BIN/psql"; _EP_PYTHON="$_MINICONDA_BIN/python"
_hb_age() { "$_PSQL" -h <IP> -p 15442 -d ExperimentPipeline-database -At \
  -c "select extract(epoch from (now()-last_seen))::int from exp_registry.worker_heartbeats where worker_id='$1'" 2>/dev/null | head -1; }
for _node in "${EP_WORKER_NODES[@]}"; do
  _age="$(_hb_age "$_node")"
  if [ -z "$_age" ] || printf '%s' "$_age" | grep -q '[^0-9]'; then
    RESULT["ep_worker_${_node}"]="skip(hb-unqueryable;refuse-blind-restart)"
    continue
  fi
  if [ "$_age" -le 600 ]; then
    RESULT["ep_worker_${_node}"]="already-up(hb=${_age}s)"
  elif [ "$DRY" = 1 ]; then
    RESULT["ep_worker_${_node}"]="STALE(hb=${_age}s)→would-restart"
  elif [ -d "$WORK/Project/ExperimentPipeline" ]; then
    if ( cd "$WORK/Project/ExperimentPipeline" && timeout 300 "$_EP_PYTHON" -m ep.cli.ep worker restart --nodes "$_node" --apply --json >/dev/null 2>&1 ); then
      _age2="$(_hb_age "$_node")"; _age2="${_age2:-?}"
      RESULT["ep_worker_${_node}"]="restarted(hb=${_age2}s)"
    else
      RESULT["ep_worker_${_node}"]="ep-restart-failed(non-fatal;see ep worker status)"
    fi
  else
    RESULT["ep_worker_${_node}"]="skip(no EP dir)"
  fi
done

# report
_any_fail=0
for k in "${!RESULT[@]}"; do [ "${RESULT[$k]}" = "START-FAILED" ] && _any_fail=1; done
if [ "$JSON" = 1 ]; then
  printf '{"boot_recover":true,"dry_run":%s' "$DRY"
  for k in tmux_restore crontab_integrity wb_backend wag_loop dream_loop tunnel ep_tunnel ep_tunnel_explicit ep_worker_minun ep_worker_plusle; do printf ',"%s":"%s"' "$k" "${RESULT[$k]:-?}"; done
  printf ',"ok":%s}\n' "$([ "$_any_fail" = 0 ] && echo true || echo false)"
else
  echo "== boot-recover $([ "$DRY" = 1 ] && echo '(DRY-RUN)') =="
  for k in tmux_restore crontab_integrity wb_backend wag_loop dream_loop tunnel ep_tunnel ep_tunnel_explicit ep_worker_minun ep_worker_plusle; do printf '  %-16s %s\n' "$k" "${RESULT[$k]:-?}"; done
  [ "$_any_fail" = 1 ] && echo "  ⚠ a BH service failed to start — check its own log (workbench-web.log / wag-standalone-tick-loop.log / cloudflared.log)"
fi
exit "$_any_fail"
