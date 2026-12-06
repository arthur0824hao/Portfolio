#!/usr/bin/env bash
# bh-rm-approval-hook.sh — direct delete gate for Claude Code.
#
# Raw rm/unlink/shred must not reach Claude's approval surface.  The hook asks
# the shared, fail-closed parser to rewrite a simple raw delete to the
# recoverable `bh rm` motor.  Bounded compound deletes are rewritten
# segment-by-segment; unsupported or ambiguous segments are denied, and an
# already-routed `bh rm` is left alone.  This hook never mutates the
# filesystem.  Keep this as a direct sibling of the CC Bash matcher: the
# general Bash dispatcher aggregates deny-only guards and therefore cannot
# carry an `updatedInput` rewrite.

set -u

# The normal path is PreToolUse (rewrite raw rm to `bh rm`).  PermissionRequest
# is a defensive second line for runtimes that skipped/renamed the pre-tool
# event: bounded raw deletes are rewritten before the user sees an approval
# prompt, while ambiguous forms are denied and only the exact adapter-generated
# `bh rm` form is allowed through unchanged.
EVENT="${1:-PreToolUse}"
case "$EVENT" in
  PreToolUse)
    REWRITE=1
    PERMISSION_REQUEST=0
    ;;
  PermissionRequest)
    REWRITE=0
    PERMISSION_REQUEST=1
    ;;
  *)
    exit 0
    ;;
esac

# The adapter uses a small Python/heredoc-free protocol today, but pin the
# shell's temporary surface for future parser/error branches as well.  A full
# /run/user tmpfs must not turn the rm approval bypass into a hook failure.
export TMPDIR="${BH_HOOK_TMPDIR:-/tmp}"

WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
CORE="$WORK_ROOT/.bh/hooks/codex-rm-nerve-core.py"

payload="$(cat 2>/dev/null || true)"
[[ -n "$payload" ]] || exit 0

# If the canonical parser is missing or fails, fail closed for probable raw
# deletes instead of reopening the native approval prompt.  This branch is
# deny-only: the caller must reissue the operation through `bh rm`.
fallback_deny_raw_delete() {
  PAYLOAD_JSON="$payload" RM_EVENT="$EVENT" /usr/bin/python3 - <<'PY' 2>/dev/null || true
import json, os, re

try:
    payload = json.loads(os.environ.get("PAYLOAD_JSON", ""))
except Exception:
    payload = None

def values(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in {"command", "cmd", "script", "shell_command", "shellCommand"} and isinstance(value, str):
                yield value
            elif isinstance(value, (dict, list)):
                yield from values(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from values(value)

raw = re.compile(r"(?:^|[;&|]\s*|\b(?:command|exec|env|nohup|time)\s+)"
                 r"(?:/[^\s;&|]+/)?(?:rm|unlink|shred)(?=\s|$)")
if not isinstance(payload, (dict, list)) or not any(raw.search(text) for text in values(payload)):
    raise SystemExit(0)

event = os.environ.get("RM_EVENT", "PreToolUse")
reason = "BH rm nerve core unavailable: raw deletion is blocked before approval; reissue through `bh rm`."
if event == "PermissionRequest":
    out = {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
        "decision": {"behavior": "deny", "message": reason}}}
else:
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
        "permissionDecision": "deny", "permissionDecisionReason": reason}}
print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
PY
}

# The core emits the native Claude PreToolUse shape:
# permissionDecision=allow + updatedInput for a bounded raw delete, and
# permissionDecision=deny for a raw command that cannot be safely translated.
if [[ -r "$CORE" ]]; then
  verdict="$(BH_RM_REWRITE="$REWRITE" BH_RM_PERMISSION_REQUEST="$PERMISSION_REQUEST" \
    /usr/bin/python3 "$CORE" <<<"$payload" 2>/dev/null || true)"
  if [[ -n "$verdict" ]]; then
    printf '%s\n' "$verdict"
    exit 0
  fi
fi
fallback_deny_raw_delete
