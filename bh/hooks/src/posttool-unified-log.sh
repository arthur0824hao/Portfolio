#!/usr/bin/env bash
# posttool-unified-log.sh — universal PostToolUse result/duration capture (P-Lark-109, Arthur A/C/A).
#
# Companion to pretool-unified-log.sh. The PreToolUse hook logs every CALL (agent/tool/snippet/ts);
# this logs every RESULT → .bh/sentinel-log/bh-unified.jsonl with phase="post" + ok + exit-ish +
# resp_size + the same snippet so a roll-up can pair pre/post on (agent,tool,snippet) to derive
# duration + fail-rate. Closes the #1 telemetry gap (no PostToolUse result/duration before this).
#
# Arthur acceptance (P-Lark-109 directive 2026-06-06) — strictly honored here:
#   - fail-open ALWAYS: any error → exit 0, never block / never fail a tool result.
#   - out-of-context: this hook prints NOTHING to stdout (no additionalContext / no payload echo) →
#     telemetry never enters any agent's context window.
#   - append-only: only appends one jsonl line; no mutation, no DB write on the hot path.
#   - no hot-path block: minimal python, no network, no locks; sub-ms append.
set -u
WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
LOG="$WORK_ROOT/.bh/sentinel-log/bh-unified.jsonl"

payload="$(cat 2>/dev/null || true)"
[ -z "$payload" ] && exit 0

# agent: PID/pane-scoped resolution — same fix + rationale as pretool-unified-log.sh
# (Finch.BH.ICDDeletionIncidentGuardRepair.20260717, mem42267/42271/42294). The old untargeted
# `tmux display-message -p '#W'` queried the ATTACHED CLIENT's globally-focused window, not the
# calling process's own pane — misattributing concurrent callers to whoever's pane had UI focus.
# Canon fix (already used by husk-stop-hook.sh / husk-stop-hook-codex.sh / touch-ledger.sh /
# session-briefing.sh): pane-resolve.sh --role "$TMUX_PANE" first (this process's own pane, `-t`
# targeted), then a `-t`-targeted #W fallback, then the untargeted query only if fully detached.
agent="${BH_AGENT:-}"
if [ -z "$agent" ] && [ -n "${TMUX_PANE:-}" ]; then
  _pr="$WORK_ROOT/.bh/scripts/sensors/pane-resolve.sh"
  [ -x "$_pr" ] && agent="$(bash "$_pr" --role "$TMUX_PANE" 2>/dev/null || true)"
  { [ -z "$agent" ] || [ "$agent" = "unknown" ]; } && agent="$(tmux display-message -t "$TMUX_PANE" -p '#W' 2>/dev/null || true)"
fi
[ -z "$agent" ] && agent="$(tmux display-message -p '#W' 2>/dev/null || true)"   # last-resort: no TMUX_PANE at all
agent="$(printf '%s' "$agent" | tr 'A-Z' 'a-z' | tr -d '[:space:]')"

python3 - "$payload" "$LOG" "${agent:-unknown}" <<'PY' 2>/dev/null
import sys, os, json, datetime
try:
    payload_raw, log_path, agent = sys.argv[1], sys.argv[2], sys.argv[3]
    d = json.loads(payload_raw)
    tool = d.get("tool_name", "") or "?"
    ti = d.get("tool_input", {}) or {}
    # same snippet field-priority as pretool → lets the roll-up pair pre/post on (agent,tool,snippet)
    snip = (ti.get("command") or ti.get("file_path") or ti.get("pattern")
            or ti.get("path") or ti.get("prompt") or ti.get("description") or "")
    if not snip:
        try: snip = json.dumps(ti, ensure_ascii=False)
        except Exception: snip = str(ti)
    snip = str(snip).replace("\n", " ")[:200]

    tr = d.get("tool_response", d.get("tool_result", {}))
    # best-effort success: explicit error flags win; else presence of a response = ok.
    ok = True
    if isinstance(tr, dict):
        if tr.get("is_error") or tr.get("error"):
            ok = False
        interrupted = bool(tr.get("interrupted"))
    else:
        interrupted = False
    # best-effort exit-ish: Bash responses sometimes carry returncode/exit; otherwise None.
    exit_code = None
    if isinstance(tr, dict):
        for k in ("returncode", "exit_code", "exitCode", "code"):
            if k in tr and isinstance(tr[k], int):
                exit_code = tr[k]; break
        if exit_code not in (None, 0):
            ok = False
    # response size (proxy for output volume) — never log the payload itself (out-of-context).
    try:
        resp_size = len(tr if isinstance(tr, str) else json.dumps(tr, ensure_ascii=False))
    except Exception:
        resp_size = 0

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {"ts": ts, "agent": agent, "tool": tool, "phase": "post",
           "ok": ok, "exit": exit_code, "interrupted": interrupted,
           "resp_size": resp_size, "snippet": snip}
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
except Exception:
    pass
PY
# NEVER print anything to stdout (out-of-context guarantee). Always succeed.
exit 0
