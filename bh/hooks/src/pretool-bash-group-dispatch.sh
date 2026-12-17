#!/usr/bin/env bash
# pretool-bash-group-dispatch.sh — live canonical CC dispatcher
# (promoted from Finch.BH.HookSupplySideReduction.20260711).
# Registered through the SSoT at
# Project/skills/skills/system/skill-system-bh-cns/registry/hooks/registry.yaml and rendered into
# ~/.claude/settings.json.  Individual guards remain separate source modules; this process is their
# single CC PreToolUse fan-in.  Codex may still wire platform-specific guards directly as declared by
# the same registry.  Do not infer live wiring from a guard's absence in settings.json: verify both
# the registry entry and this dispatcher's SUBSCRIPTS list.
#
# WHY THIS EXISTS (mem35847/35848, 2026-07-11 Woodpecker RAM-exhaustion diagnosis): under RAM/swap
# pressure, every `python3 -c pass` cold-start on this NFS-hosted miniconda measured ~3s (vs 17ms for a
# local /bin/true). The live PreToolUse "Bash|Read|Grep|Glob" matcher group fires FIVE separate
# `bh <script>` process launches per Bash/Read/Grep/Glob tool call — pretool-memory-first.sh,
# pretool-bare-nerve-log.sh, pretool-raw-pane-write-guard.sh, pretool-clobber-family-guard.sh,
# pretool-hookless-commit-guard.sh — of which 4 unconditionally spawn a NESTED python3 interpreter
# regardless of whether the command is even git/tmux-shaped. Under memory pressure that is up to
# 5 `bh`-router forks + 5 script execs + 4 nested python3 forks = ~14 process spawns for one tool call,
# in the single hottest matcher group in the whole hook config.
#
# WHAT THIS DOES: cuts the OUTER fan-out from 5 `bh <script>` process launches to 1, by invoking the
# SAME FIVE SCRIPT FILES VERBATIM — unmodified, byte-for-byte, called exactly as settings.json calls them
# today (same stdin payload, same entry point) — from inside one dispatcher process, then aggregating
# their exit codes / stdout / stderr into a single PreToolUse verdict. ZERO regex/matching logic was
# rewritten or transcribed — that is deliberate: these are security-relevant guards (raw-pane-write-guard,
# clobber-family-guard, hookless-commit-guard each exist because of a REAL incident where the previous
# absence of the guard cost real work — see their own header comments), and re-deriving their trigger
# conditions by hand in a merged script would be the single highest-risk way to do this consolidation.
# Reusing the files as-is means the ONLY new code is the aggregation logic below, and that is what the
# regression PAT (pretool-bash-group-dispatch-pat.sh, in this same proposals dir) exists to prove safe.
#
# WHAT THIS DOES NOT DO (explicitly out of scope for this pass, left as documented follow-on):
#   - Does NOT reduce the 4 nested python3 spawns inside the 5 sub-scripts. That would require either
#     (a) a cheap bash/case pre-filter before each python3 spawn (e.g. skip clobber-family-guard's python3
#     entirely if the command string does not contain the literal substring "git" — provably safe as a
#     STRICT SUPERSET pre-filter since the guard's own regex requires "git" as a substring too), or
#     (b) extracting the 4 scripts' python bodies into importable functions called from ONE python3
#     process. Both are real, valuable follow-ons but were judged too risky to build+verify in the same
#     pass as this shell-level merge — (a) requires re-deriving each guard's trigger surface by hand
#     (same risk class this proposal deliberately avoided) and (b) is an actual refactor of 4 independent
#     regex-heavy files. Left for a dedicated follow-up WPT with its own regression PAT.
#   - Does NOT fold in pretool-three-book-preedit.py (Edit|Write|MultiEdit matcher) or
#     pretool-unified-log.sh (catch-all matcher) — different matcher scope, already single-hook groups,
#     folding them in for a "literally one PreToolUse hook total" would require handling `additionalContext`
#     (unified-log's AskUserQuestion case) alongside `permissionDecision:deny` in one aggregator, which is
#     buildable but adds surface area for a use-case (2 already-cheap hooks) that wasn't the RAM driver.
#   - Does NOT touch pretool-memory-first.sh's or pretool-bare-nerve-log.sh's applies_to_cortex scoping.
#     The SSoT registry (Project/skills/skills/system/skill-system-bh-cns/registry/hooks/registry.yaml) shows pretool-memory-first and
#     pretool-bare-nerve-log scoped to applies_to_cortex:[Finch,Lark] while raw-pane-write-guard /
#     clobber-family-guard / hookless-commit-guard are scoped to a WIDER set
#     [Aster,Finch,Lark,Owl,Raven,Shrike] (raw-pane-write-guard also has a separate matcher_cc override and
#     applies_to_platforms:[cc,codex]). How that per-cortex scoping actually resolves into what is live in
#     ~/.claude/settings.json (a single per-$HOME file) was NOT reverse-engineered before this pass — that
#     is exactly the kind of thing that must be understood COLD, not assumed, before this proposal is
#     promoted to a registry entry. Flagging it here so the next person does not skip it.
#
# CONTRACT (matches Claude Code's PreToolUse hook protocol exactly — see hooks docs "PreToolUse decision
# control"): stdin = the tool-call JSON payload (tool_name/tool_input), forwarded byte-identical to each
# of the 5 sub-scripts. Output: exit 0 + silent = allow. exit 2 + stderr = deny (Claude Code surfaces
# stderr as the reason). exit 0 + a `{"hookSpecificOutput":{"permissionDecision":"deny",...}}` JSON on
# stdout = also deny (the richer, non-exit-code form some sub-scripts use).
#
# AGGREGATION RULE (the only new logic in this file):
#   - Run all 5 sub-scripts with the SAME payload, in the SAME order they appear in settings.json today.
#   - Any sub-script that denies (exit 2+stderr, OR JSON permissionDecision:deny on stdout) contributes
#     its message to a "denies" list.
#   - Zero denies → exit 0, silent (identical to today: none of these 5 emit anything on an allow verdict).
#   - Exactly one deny → forward it VERBATIM in whatever form that sub-script used (exit2+stderr stays
#     exit2+stderr; JSON-deny stays JSON-deny) — byte-identical to what Claude Code would see from that
#     single hook today. This is the overwhelmingly common case (a command triggers at most one guard).
#   - Two or more simultaneous denies (empirically real — e.g. a bare `git stash` with no `bh` prefix
#     trips BOTH pretool-bare-nerve-log's side-effect-no-bh-prefix deny AND
#     pretool-clobber-family-guard's whole-tree-stash deny today) → emit ONE exit-2+stderr combining all
#     denying messages, each labeled by source script. KNOWN, DELIBERATE DIFFERENCE from today: Claude
#     Code's own docs do not specify how it aggregates N>1 simultaneous parallel PreToolUse denies for the
#     SAME event (confirmed via code.claude.com/docs/en/hooks.md fetch, 2026-07-18 — "parallel execution"
#     is documented, multi-deny-reason aggregation is not), so today's actual displayed behavior for this
#     rare overlap case is itself unverified/unspecified. This dispatcher's behavior for that case
#     (show all reasons) is a strictly INFORMATIVE superset, not a safety regression: the tool call is
#     blocked either way.
#
# Fail-open POLICY: this dispatcher mirrors the fail-open posture already declared by 4 of its 5
# sub-scripts (memory-first / bare-nerve-log / clobber-family-guard / hookless-commit-guard all say
# "fail-open ALWAYS" in their own headers; raw-pane-write-guard fails open on unreadable payload / unknown
# seat data too). If the dispatcher itself hits an unexpected error running the aggregation (not from a
# sub-script — a bug in THIS file), it fails open (exit 0) rather than blocking every tool call in the
# system on a dispatcher bug — matching the existing posture, not inventing a new one.

set -u
WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
HOOKS_DIR="$WORK_ROOT/.bh/hooks"

SUBSCRIPTS=(
  "pretool-memory-first.sh"
  "pretool-bare-nerve-log.sh"
  "pretool-raw-pane-write-guard.sh"
  "pretool-clobber-family-guard.sh"
  "pretool-hookless-commit-guard.sh"
)

payload="$(cat 2>/dev/null || true)"
# Empty payload: every sub-script already fail-opens on this (documented in each header) — dispatcher
# matches that without even spawning them.
[ -z "$payload" ] && exit 0

tmp_payload="$(mktemp 2>/dev/null || true)"
if [ -z "$tmp_payload" ] || [ ! -w "$tmp_payload" ]; then
  # Cannot even stage the payload for re-feeding — fail open exactly like every sub-script would on its
  # own I/O failure.
  exit 0
fi
trap 'rm -f "$tmp_payload" "${tmp_payload}".out.* "${tmp_payload}".err.* "${tmp_payload}".rc.* 2>/dev/null || true' EXIT
printf '%s' "$payload" > "$tmp_payload" 2>/dev/null || exit 0

deny_json=""      # first JSON-form deny seen (verbatim passthrough for the single-deny case)
deny_count=0
combined_msg=""

for name in "${SUBSCRIPTS[@]}"; do
  script="$HOOKS_DIR/$name"
  [ -x "$script" ] || [ -f "$script" ] || continue   # a missing sub-script fails open for ITS check only
  out_f="${tmp_payload}.out.$name"
  err_f="${tmp_payload}.err.$name"
  bash "$script" < "$tmp_payload" > "$out_f" 2> "$err_f"
  rc=$?
  out="$(cat "$out_f" 2>/dev/null || true)"
  err="$(cat "$err_f" 2>/dev/null || true)"

  is_deny=0
  msg=""
  if [ "$rc" -eq 2 ]; then
    is_deny=1
    msg="$err"
  elif [ -n "$out" ] && printf '%s' "$out" | grep -q '"permissionDecision"[[:space:]]*:[[:space:]]*"deny"'; then
    is_deny=1
    # extract permissionDecisionReason for the combined-message path; keep raw JSON for the single-deny
    # passthrough path.
    msg="$(printf '%s' "$out" | python3 -c '
import json,sys
try:
    d=json.load(sys.stdin)
    print(d.get("hookSpecificOutput",{}).get("permissionDecisionReason",""))
except Exception:
    pass
' 2>/dev/null || true)"
    [ -z "$deny_json" ] && deny_json="$out"
  fi

  if [ "$is_deny" -eq 1 ]; then
    deny_count=$((deny_count + 1))
    combined_msg="${combined_msg}$([ -n "$combined_msg" ] && printf '\n\n')[$name] $msg"
  fi
done

if [ "$deny_count" -eq 0 ]; then
  exit 0
elif [ "$deny_count" -eq 1 ]; then
  # Single denier: forward byte-identical to what that one hook would have produced standalone.
  if [ -n "$deny_json" ]; then
    printf '%s\n' "$deny_json"
    exit 0
  else
    printf '%s\n' "$combined_msg" | sed -E 's/^\[[^]]+\] //' >&2
    exit 2
  fi
else
  # Multiple simultaneous deniers (documented above as the one known, deliberate, non-regressive
  # difference from today's unspecified multi-deny aggregation): combine into one exit-2+stderr verdict.
  printf '⛔ [pretool-bash-group-dispatch] %d guards denied this call:\n\n%s\n' "$deny_count" "$combined_msg" >&2
  exit 2
fi
