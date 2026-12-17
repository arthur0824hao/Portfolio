#!/usr/bin/env bash
# web-gateway keepalive — restart cloudflared tunnel if dead.
# Fix 2026-05-25 (Finch BH.WebGateway.KeepaliveFix.Finch.20260525):
#   - LOG path: .tkt/sentinel-log/ (legacy) → .bh/sentinel-log/ per IR-no-syslog
#   - binary-missing escalation: emit antigen instead of silent fail
#   - exit code semantics: 0=tunnel alive OR restarted; 1=cannot recover
# Fix 2026-09-08 (Woodpecker P0 GatewayKeepaliveNv960SiteIdentity): site identity was a hardcoded
# `node-x|node-c` allowlist that refused every other hostname — including node-b, the host the tunnel
# had actually lived on since 2026-08-23 (Arthur relocation) with NOTHING scheduled to restart it there
# (no keepalive cron on node-b at all). Measured: <PRIVATE_HOST> down 2026-09-08 08:47-09:12,
# manual recovery `cloudflared tunnel --config cloudflared-config-node-b.yaml run` (no name arg — node-b's
# credentials-file + config `tunnel:` UUID fully qualify it), pid 755906.
#
# Legality is now data-driven instead of a fixed allowlist: a host is a legal tunnel site iff it has a
# resolvable cloudflared config here (see _gwk config resolution below) AND either it is the declared
# `.bh/config/wb-tunnel-active-site`, OR a `web-gateway-relocated-<host>.flag` names it. An unrecognized
# hostname still gets the exact typed refusal it always has (negative control: `hostname=bogus` style
# unknown sites must still fail — this script never silently starts a tunnel nowhere is provisioned for).
#
# This also formalizes into canon a live-only patch that was hand-applied on node-c's tree 2026-08-23 (owl,
# "[2026-08-23 owl] RELOCATED... flag 存在即 no-op") but never committed: a
# `web-gateway-relocated-<host>.flag` naming a DIFFERENT host than the one running this script means the
# tunnel duty moved away from here — unconditional no-op, touch nothing local. Generalized so the SAME
# mechanism also lets the flag's *named* host run (previously only the giving-up side was encoded).
set -uo pipefail

# host-agnostic WORK_ROOT: derive from THIS script's own location. Site identity must come from hostname,
# because node-x and node-c see the same shared Work path; path-derived identity turns both into node-c.
_gwk_self="$(readlink -f "${BASH_SOURCE[0]:-$0}" 2>/dev/null || printf '%s' "${BASH_SOURCE[0]:-$0}")"
WORK_ROOT="${WORK_ROOT:-$(cd "$(dirname "$_gwk_self")/../../.." 2>/dev/null && pwd)}"
LOG="$WORK_ROOT/.bh/sentinel-log/cloudflared.log"
ANTIGEN_DIR="$WORK_ROOT/.bh/sentinel-state/antigen"
PIDFILE="$WORK_ROOT/.bh/sentinel-state/web-gateway-cloudflared.pid"
CLOUDFLARED="$WORK_ROOT/.bh/bin/cloudflared"   # arch-correct migrated binary (aarch64 on node-x); fall back to $HOME
[ -x "$CLOUDFLARED" ] || CLOUDFLARED="$HOME/cloudflared"

mkdir -p "$(dirname "$LOG")" 2>/dev/null
mkdir -p "$ANTIGEN_DIR" 2>/dev/null

emit_antigen() {
  local sev="$1" detail="$2"
  printf '{"ts":"%s","module":"gateway","test":"keepalive","severity":"%s","detail":"%s"}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$sev" "$detail" > "$ANTIGEN_DIR/gateway-keepalive.antigen" 2>/dev/null
}

clear_antigen() {
  rm -f "$ANTIGEN_DIR/gateway-keepalive.antigen" 2>/dev/null
}

# Step 1: binary check
if [ ! -x "$CLOUDFLARED" ]; then
  if command -v cloudflared >/dev/null 2>&1; then
    CLOUDFLARED="$(command -v cloudflared)"
  else
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ERROR: cloudflared binary missing at \$HOME/cloudflared AND not in PATH. Auto-update bug suspected. Recovery: curl -L -o ~/cloudflared.new https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x ~/cloudflared.new && mv ~/cloudflared.new ~/cloudflared" >> "$LOG"
    emit_antigen "blocker" "cloudflared binary missing"
    exit 1
  fi
fi

# --- site identity (2026-09-08 fix) ------------------------------------------------------------
_this_site="$(hostname -s 2>/dev/null || hostname)"

# Relocation flags: `web-gateway-relocated-<host>.flag` names the host tunnel duty currently belongs
# to. A flag naming a DIFFERENT host than me => the duty moved away from wherever I run; unconditional
# no-op (do not even evaluate active/standby below, do not pkill anything local — this is a stronger
# statement than "standby", it means this whole tree/host is out of the picture). A flag naming ME is a
# legality override handled with the active-site check further down, not a no-op.
_gwk_relocated_away=0
_gwk_relocated_to_me=0
for _gwk_flag in "$WORK_ROOT"/.bh/sentinel-state/web-gateway-relocated-*.flag; do
  [ -e "$_gwk_flag" ] || continue
  _gwk_flag_host="$(basename "$_gwk_flag")"
  _gwk_flag_host="${_gwk_flag_host#web-gateway-relocated-}"
  _gwk_flag_host="${_gwk_flag_host%.flag}"
  if [ "$_gwk_flag_host" = "$_this_site" ]; then
    _gwk_relocated_to_me=1
  else
    _gwk_relocated_away=1
  fi
done
if [ "$_gwk_relocated_away" -eq 1 ] && [ "$_gwk_relocated_to_me" -ne 1 ]; then
  exit 0
fi

# Resolve this host's cloudflared config: per-host `cloudflared-config-<host>.yaml` first (node-b today
# — it has never had a plain `cloudflared-config.yaml`, see .pre-ssh-tcp/.preimage-node-c-origin
# siblings), else the explicit legacy map for the two hosts that share this one NFS tree and have only
# ever had the plain file (node-c, node-x). No match at all (node-x included — retired, never had either
# file; any other hostname) => unknown site, same refusal contract as the old hardcoded allowlist.
CONFIG=""
_gwk_per_host="$WORK_ROOT/.bh/modules/web-gateway/cloudflared-config-$_this_site.yaml"
if [ -f "$_gwk_per_host" ]; then
  CONFIG="$_gwk_per_host"
else
  case "$_this_site" in
    node-c|node-x)
      _gwk_shared="$WORK_ROOT/.bh/modules/web-gateway/cloudflared-config.yaml"
      [ -f "$_gwk_shared" ] && CONFIG="$_gwk_shared"
      ;;
  esac
fi
if [ -z "$CONFIG" ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ERROR: unknown WB site hostname=$_this_site; refusing tunnel mutation" >> "$LOG"
  emit_antigen "blocker" "unknown WB site hostname=$_this_site"
  exit 1
fi

# WB switch (Finch-439 dual-site): only the ACTIVE site runs the shared <PRIVATE_HOST> tunnel.
# `.bh/config/wb-tunnel-active-site` = node-x|node-c|node-b (default node-c). Standby stops only
# this keepalive's WB tunnel and NEVER restarts it — otherwise this keepalive fights the standby guard
# and the tunnel flaps (Cloudflare then random-routes across two divergent backends). Mirror of the
# flag-gate in workbench-guard.sh; both keepalives must agree or the singleton breaks.
_wb_active=$(tr -d '[:space:]' < "$WORK_ROOT/.bh/config/wb-tunnel-active-site" 2>/dev/null)
_wb_active="${_wb_active:-node-c}"
# node-x RETIRED (finch-431/node-b unreachable): a stale/rewritten flag=node-x must NOT standby the reachable
# site (that stopped node-c's tunnel → <PRIVATE_HOST> 530; Lark P0 recurrence 2026-07-16). Coerce to the
# sole active default so the flag fails OPEN, not closed. Mirrors the same guard in workbench-guard.sh.
[ "$_wb_active" = node-x ] && _wb_active=node-c

# 2026-09-08: a relocation flag naming ME overrides a stale/disagreeing active-site file — I run even
# if `wb-tunnel-active-site` still names someone else, mirroring the pre-fix contract from the other
# side (whoever the flag names was always meant to be the one running; only the giving-up half was
# ever encoded before).
if [ "$_this_site" != "$_wb_active" ] && [ "$_gwk_relocated_to_me" -ne 1 ]; then
  # Match the exact launch command, not the process name: other services run cloudflared too.
  _gwk_stop_cmd="$CLOUDFLARED tunnel --config $CONFIG run"
  case "$_this_site" in node-c|node-x) _gwk_stop_cmd+=" bh-workbench" ;; esac
  _gwk_stop_pat="$_gwk_stop_cmd"
  for _gwk_meta in '\' '.' '^' '$' '*' '+' '?' '(' ')' '[' ']' '{' '}' '|'; do
    _gwk_stop_pat="${_gwk_stop_pat//"$_gwk_meta"/\\$_gwk_meta}"
  done
  if pkill -u "$EUID" -fx -- "$_gwk_stop_pat" 2>/dev/null; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) gateway-keepalive: standby ($_this_site, active=$_wb_active) — WB tunnel stopped, not restarting" >> "$LOG"
  fi
  exit 0
fi

# Tunnel process pattern: match any config-based run — node-c/node-x pass a trailing tunnel name
# (`run bh-workbench`); node-b's measured-working invocation omits it (see Step 3) — but never the
# separate CoolEnglish quick-tunnel (`cloudflared tunnel --url ...`, no --config/run at all; Finch
# 2026-07-08, storm-signals.py sig_cloudflared_singleton comment).
_gwk_proc_pat='cloudflared.*tunnel.*--config.*run'

# Step 2: tunnel process check
_gwk_alive_pid="$(pgrep -f "$_gwk_proc_pat" 2>/dev/null | head -n1)"
if [ -n "$_gwk_alive_pid" ]; then
  echo "tunnel alive pid=$_gwk_alive_pid"
  clear_antigen
  exit 0
fi

# Step 3: restart tunnel. node-c/node-x keep their proven `run bh-workbench` invocation; other legal
# sites (node-b) use the measured-working invocation without the trailing name — config's `tunnel:`
# UUID + `credentials-file:` fully qualify the tunnel without it (manual recovery 2026-09-08 09:12,
# pid 755906, no name arg, worked).
case "$_this_site" in
  node-c|node-x) setsid "$CLOUDFLARED" tunnel --config "$CONFIG" run bh-workbench >> "$LOG" 2>&1 < /dev/null & ;;
  *)            setsid "$CLOUDFLARED" tunnel --config "$CONFIG" run             >> "$LOG" 2>&1 < /dev/null & ;;
esac
PID=$!
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) web-gateway-keepalive restarted pid=$PID" >> "$LOG"
printf '%s\n' "$PID" > "$PIDFILE" 2>/dev/null

# Step 4: verify the detached child. Allow bounded exec/startup latency instead of judging the launcher PID.
_startup_misses=0
while [ "$_startup_misses" -lt 3 ]; do
  sleep 1
  if pgrep -f "$_gwk_proc_pat" >/dev/null 2>&1; then
    clear_antigen
    exit 0
  fi
  _startup_misses=$((_startup_misses + 1))
done
if [ "$_startup_misses" -ge 3 ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ERROR: tunnel restart failed; no detached child after 3 probes (launcher=$PID)" >> "$LOG"
  emit_antigen "warning" "tunnel restart failed launcher=$PID"
  exit 1
fi
