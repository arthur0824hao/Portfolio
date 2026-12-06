#!/usr/bin/env bash
# injection-surface-stop-hook.sh — Q3=D(a) session-local Stop-hook (Woodpecker-62 wpt-bundle node
# bh.hooks.injection-surface-stop-hook.finch; Finch, 2026-07-18).
#
# ENFORCES: an injection-surface file (per `bh injection-surface-exposure`'s SURFACE list —
# CLAUDE.md / AGENTS.md / IRON_RULES / core-brief / personas / prompts / skills / agent-slots /
# common_sense.yaml / role_bundles.yaml) touched THIS SESSION and left uncommitted → block
# end-of-turn until it is committed. Files that were ALREADY dirty when the session started are
# EXEMPT — this hook does not chase pre-existing WIP ("dirty-at-entry baseline，不追究進場前已髒",
# plan.json node description); it only stops NEW injection-surface dirt from being created and
# abandoned. Paired with injection-surface-baseline.sh (SessionStart), which snapshots the
# dirty-at-entry set this hook diffs against.
#
# WHY (Q3 causal evidence, woodpecker-62 answer.md): the injection-surface sensor caught a 33-day
# uncommitted backlog once (2026-07-14) and the mechanism that produced it (disk injection, no
# behavior-point gate) is unchanged — a sibling surface (icd-operator SKILL) already regrew once in
# 29 days after being cleaned (W64). A sensor alone is luck: it only gets read when someone happens
# to look. This is the behavior-point gate — the one layer that does not depend on an agent
# remembering to check.
#
# SAFE ROLLOUT (identical shape to husk-stop-hook.sh — Aster review mandate: never blanket-hard-block):
#   KILL-SWITCH: .bh/config/injection-surface-stop-hook.OFF present → exit 0 (shared with the
#                baseline hook; BH_INJSURF_OFF_FILE isolated override for PAT/self-test).
#   ENABLE:      BH_INJSURF_ENABLED=1 env OR .bh/config/injection-surface-stop-hook.enabled lists
#                this agent ("agent" or "agent: dryrun|enforce"). Default: nobody listed → exit 0
#                (matches husk's staged single-agent-first rollout doctrine).
#   PER-AGENT:   BH_INJSURF_AGENTS=csv further narrows (optional).
#   MODE:        config-line mode > env BH_INJSURF_MODE > dryrun (default; only logs would-block).
#   BLOCK-CAP:   consecutive-block anti-deadlock backstop (BH_INJSURF_BLOCK_CAP, default 25) —
#                mirrors husk guard B; a stuck commit path (e.g. broken pre-commit hook) can never
#                wedge a session forever.
#   BASELINE-MISSING FAIL-OPEN: no baseline snapshot for this agent (SessionStart didn't run /
#                feature just enabled mid-session / snapshot write failed) → cannot tell
#                "touched this session" from "always was dirty" → exit 0, logged. Never guess toward
#                blocking.
#   SENSOR FAIL-OPEN: `injection-surface-exposure.py --json` errors / empty / unparseable → exit 0,
#                logged.
#   SELF-TEST:   injection-surface-stop-hook.sh --self-test → dry logic check, no stdin/no injection.
#
# OUTPUT CONTRACT (matches husk-stop-hook.sh, the sibling ALREADY wired live in this exact Stop
# chain — deliberately reusing its protocol rather than introducing a second one):
#   block   → stdout {"decision":"block","reason":"..."} , process exit 0 (Claude Code's Stop hook
#             reads the "decision" field on stdout; an exit-code-based block would be a second,
#             inconsistent protocol living in the same settings.json Stop array as husk-stop-hook.sh).
#   allow   → exit 0, empty stdout.
#
# READ-ONLY, ALWAYS: this hook NEVER runs `git add` / `git commit` / `git stage` / any git-mutating
# command — it only reads git status (via the injection-surface-exposure.py sensor, itself
# documented READ-ONLY) and its own tiny state files. PAT cell (c) asserts this by grepping this
# exact source file for stage/commit verbs and by checking `git diff --cached` stays empty after a run.
set -uo pipefail

WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
STATE_DIR="$WORK_ROOT/.bh/sentinel-state/injection-surface-stop-hook"
# SENSOR is resolved relative to THIS SCRIPT's own real location, NOT $WORK_ROOT — WORK_ROOT names
# the repo being SCANNED (overridden by the PAT to an isolated temp repo), while the sensor tooling
# itself always lives alongside this hook in the one real checkout. Passing WORK_ROOT through as an
# env var (already inherited from the environment) still tells the sensor which repo to `git -C` against.
HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
SENSOR="$HOOK_DIR/../scripts/sensors/injection-surface-exposure.py"
LOG="$WORK_ROOT/.bh/sentinel-log/injection-surface-stop-hook/dryrun.jsonl"

# ---- SELF-TEST (pure logic, no stdin/no injection) ----
if [ "${1:-}" = "--self-test" ]; then
  fail=0
  ( unset BH_INJSURF_ENABLED; BH_AGENT=__selftest_noagent__ bash "$0" </dev/null >/dev/null 2>&1 ) \
    && echo "PASS gated-off default (not enabled)" || { echo "FAIL gated-off default"; fail=1; }
  ks="$(mktemp -u "${TMPDIR:-/tmp}/injsurf-stop-selftest-off.XXXXXX")"; touch "$ks"
  ( BH_INJSURF_OFF_FILE="$ks" BH_INJSURF_ENABLED=1 BH_AGENT=finch bash "$0" </dev/null >/dev/null 2>&1 ) \
    && echo "PASS kill-switch exit0" || { echo "FAIL kill-switch"; fail=1; }
  rm -f "$ks"
  out="$(BH_INJSURF_ENABLED=1 BH_INJSURF_MODE=dryrun BH_AGENT=__selftest_noagent2__ bash "$0" </dev/null 2>/dev/null)"; rc=$?
  if [ $rc -eq 0 ] && ! printf '%s' "$out" | grep -q '"decision"'; then
    echo "PASS no-baseline fail-open (no decision emitted)"
  else
    echo "FAIL no-baseline fail-open (rc=$rc out=$out)"; fail=1
  fi
  [ $fail -eq 0 ] && { echo "SELF-TEST: ALL PASS"; exit 0; } || { echo "SELF-TEST: FAIL"; exit 1; }
fi

# ---- GATE 0: kill-switch ----
[ -f "${BH_INJSURF_OFF_FILE:-$WORK_ROOT/.bh/config/injection-surface-stop-hook.OFF}" ] && exit 0

# ---- AGENT resolution (canonical pane-resolve.sh --role pattern, same as husk-stop-hook.sh) ----
AGENT="${BH_AGENT:-}"
if [ -z "$AGENT" ] && [ -n "${TMUX_PANE:-}" ]; then
  [ -x "$WORK_ROOT/.bh/scripts/sensors/pane-resolve.sh" ] && AGENT="$(bash "$WORK_ROOT/.bh/scripts/sensors/pane-resolve.sh" --role "$TMUX_PANE" 2>/dev/null || true)"
  { [ -z "$AGENT" ] || [ "$AGENT" = "unknown" ]; } && AGENT="$(tmux display-message -t "$TMUX_PANE" -p '#W' 2>/dev/null || true)"
fi
[ -n "$AGENT" ] || exit 0
AGENT="$(printf '%s' "$AGENT" | tr 'A-Z' 'a-z')"

# ---- ENABLE ----
ENABLED=""; _CFG_MODE=""
[ "${BH_INJSURF_ENABLED:-}" = "1" ] && ENABLED="1"
ECFG="$WORK_ROOT/.bh/config/injection-surface-stop-hook.enabled"
if [ -f "$ECFG" ]; then
  _line="$(grep -iE "^[[:space:]]*${AGENT}([[:space:]]*:.*)?[[:space:]]*$" "$ECFG" 2>/dev/null | head -1)"
  if [ -n "$_line" ]; then
    ENABLED="1"
    case "$_line" in *:*) _CFG_MODE="$(printf '%s' "${_line#*:}" | tr -d '[:space:]' | tr 'A-Z' 'a-z')" ;; esac
  fi
fi
[ "$ENABLED" = "1" ] || exit 0
if [ -n "${BH_INJSURF_AGENTS:-}" ]; then
  case ",${BH_INJSURF_AGENTS},," in *",$AGENT,"*) : ;; *) exit 0 ;; esac
fi

# drain stdin (Claude Code passes a JSON payload to Stop hooks; we don't need its fields but must
# not leave the pipe unread)
cat >/dev/null 2>&1 || true

MODE="${_CFG_MODE:-${BH_INJSURF_MODE:-dryrun}}"
mkdir -p "$(dirname "$LOG")" "$STATE_DIR" 2>/dev/null || true

# ---- BASELINE fail-open: no snapshot for this agent → cannot tell touched-this-session vs pre-existing ----
BASE_FILE="$STATE_DIR/${AGENT}.baseline.json"
if [ ! -f "$BASE_FILE" ]; then
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"injsurf_fail_open":"no-baseline","note":"SessionStart snapshot missing — cannot distinguish touched-this-session from pre-existing dirt; not blocking"},ensure_ascii=False))' "$AGENT" >> "$LOG" 2>/dev/null || true
  exit 0
fi

# ---- SENSOR fail-open: live scan must succeed and parse ----
[ -f "$SENSOR" ] || exit 0
current_json="$(python3 "$SENSOR" --json 2>/dev/null || true)"
if [ -z "$current_json" ]; then
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"injsurf_fail_open":"sensor-empty"},ensure_ascii=False))' "$AGENT" >> "$LOG" 2>/dev/null || true
  exit 0
fi

# ---- newly-dirty = (current dirty ∩ surface)  MINUS  (baseline dirty-at-entry) ----
base_json="$(cat "$BASE_FILE" 2>/dev/null || echo '{}')"
newly="$(python3 -c '
import json, sys
try:
    cur = json.loads(sys.argv[1])
    base = json.loads(sys.argv[2])
except Exception:
    print("__PARSE_ERROR__")
    sys.exit(0)
cur_paths = {f["path"] for f in cur.get("findings", [])}
base_paths = set(base.get("paths", []))
for p in sorted(cur_paths - base_paths):
    print(p)
' "$current_json" "$base_json" 2>/dev/null || true)"

if [ "$newly" = "__PARSE_ERROR__" ]; then
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"injsurf_fail_open":"parse-error"},ensure_ascii=False))' "$AGENT" >> "$LOG" 2>/dev/null || true
  exit 0
fi

BLOCK_STATE="$STATE_DIR/${AGENT}.blockstate.json"
if [ -z "$newly" ]; then
  rm -f "$BLOCK_STATE" 2>/dev/null || true
  exit 0
fi

# ---- block-count-cap anti-deadlock backstop (same shape as husk-stop-hook.sh guard B) ----
fp="$(printf '%s' "$newly" | tr '\n' ',')"
BLOCK_CAP="${BH_INJSURF_BLOCK_CAP:-25}"
prev_fp=""; prev_n=0
if [ -f "$BLOCK_STATE" ]; then
  prev_fp="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(d.get("fp",""))
except Exception:print("")' "$BLOCK_STATE" 2>/dev/null || echo "")"
  prev_n="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(int(d.get("n",0)))
except Exception:print(0)' "$BLOCK_STATE" 2>/dev/null || echo 0)"
fi
if [ -n "$prev_fp" ] && [ "$fp" = "$prev_fp" ] && [ "${prev_n:-0}" -ge "$BLOCK_CAP" ] 2>/dev/null; then
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"injsurf_pass":"block-count-cap-reached","cap":int(sys.argv[2])},ensure_ascii=False))' "$AGENT" "$BLOCK_CAP" >> "$LOG" 2>/dev/null || true
  exit 0
fi
next_n=1; [ "$fp" = "$prev_fp" ] && next_n=$((prev_n + 1))
python3 -c 'import json,sys
open(sys.argv[1],"w").write(json.dumps({"fp":sys.argv[2],"n":int(sys.argv[3])}))' "$BLOCK_STATE" "$fp" "$next_n" 2>/dev/null || true

file_list="$(printf '%s' "$newly" | sed 's/^/  - /')"
reason_txt="[src=injection-surface-stop-hook] 本 session 動過的注入面檔還沒 commit，不准結束 turn：
${file_list}

這些檔會被【每一個之後的 session】從磁碟直接讀進 context（core-brief / persona / prompt / skill）；
沒 commit = 一次 git restore 或乾淨簽出就悄悄回退。commit 它們（或還原改動）再結束這輪。
（kill-switch: touch .bh/config/injection-surface-stop-hook.OFF；只認本 session 動過的檔，進場前已髒的
不算，見 .bh/config/injection-surface-stop-hook.enabled 設定 dryrun/enforce；連續 ${BLOCK_CAP} 次同一
fingerprint 會停止重擋，防 deadlock）"

if [ "$MODE" = "enforce" ]; then
  python3 -c 'import json,sys;print(json.dumps({"decision":"block","reason":sys.argv[1]},ensure_ascii=False))' "$reason_txt"
  exit 0
else
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"would_block":True,"files":[f for f in sys.argv[2].split(",") if f],"mode":"dryrun"},ensure_ascii=False))' "$AGENT" "$fp" >> "$LOG" 2>/dev/null || true
  exit 0
fi
