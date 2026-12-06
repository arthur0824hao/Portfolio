#!/usr/bin/env bash
# defer-excuse-advisory — Finch.BH.DeferExcuseArticulationDebtHookCalibration.20260722 ADVISORY Stop-hook.
#
# RETIRED FROM LIVE STOP WIRING 2026-09-08 (TTL NO-GO): the completed calibration observed no
# genuine detections across the detector-completed denominator, so precision was unmeasurable and
# blocking promotion was unsupported. The module was removed from stop-compositor.sh and disabled
# in the BH-CNS hook registry/Codex render. This implementation remains runnable only as a preserved,
# directly tested audit/rollback artifact; it is not an active global hook.
#
# 2026-08-13 denominator repair: the original detector logged only BLOCK candidates, making "never
# ran" indistinguishable from "ran and saw nothing". The append-only invocation tally below records
# verdict only (never turn text) so any future bounded reevaluation must report N with its denominator.
#
# Runs defer-excuse-detect on the agent's final assistant turn and LOGS block-candidates to a
# calibration ledger — it NEVER blocks the stop (always exit 0), same discipline as
# friction-bypass-advisory.sh.
#
# stdin = {"session_id","transcript_path","stop_hook_active",...} (Claude Code) OR inline last-message (Codex).
# FAIL-OPEN everywhere: any error / no text → exit 0. Kill-switch: BH_DEFER_EXCUSE_ADVISORY_OFF=1 or the .OFF file.
set -uo pipefail
WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
LOG="$WORK_ROOT/.bh/sentinel-log/defer-excuse-calibration.jsonl"
DETECT="$WORK_ROOT/.bh/scripts/defer-excuse-detect.py"
# Aster peer-review finding (2026-07-22, note/ICD/peer_review_failed/finch-20260722-defer-excuse-hook-
# wiring-decision): logging a ~400-char slice of the assistant's FINAL reply is a real data-
# minimization gap (ironic, given this same reviewer's prior P0 catch of Finch.BH.
# CredentialExposureSettingsContainment.20260722 the same day) -- a turn that happened to discuss a
# secret while ALSO tripping the defer-excuse pattern would persist that secret to this log verbatim.
# Reuse the CANONICAL, already-self-tested redaction core (bh-log-redact.py's redact(), the same one
# BH.log's own command sinks use for exactly this purpose) rather than inventing a new scrubber.
LOG_REDACT="$WORK_ROOT/.bh/scripts/bh-log-redact.py"
# ★the denominator. verdict/state ONLY — never any turn text, so it carries no data-minimization
#   risk of its own (that is the whole reason the ledger above needs a redactor and this one does not).
TALLY="$WORK_ROOT/.bh/sentinel-log/defer-excuse-invocations.jsonl"
_tally() {
  # single short append; concurrent Stops from different sessions are fine at this size.
  # every failure mode is swallowed — a calibration counter must never be able to wedge a stop.
  { printf '{"ts":"%s","state":"%s"}\n' "$(date -Iseconds 2>/dev/null || echo unknown)" "$1" \
      >> "$TALLY"; } 2>/dev/null || true
}

# kill-switches (mirror husk-stop-hook.OFF convention)
[ -n "${BH_DEFER_EXCUSE_ADVISORY_OFF:-}" ] && exit 0
[ -f "$WORK_ROOT/.bh/config/defer-excuse-advisory.OFF" ] && exit 0
[ -f "$DETECT" ] || exit 0   # detector missing → no-op

raw="$(cat 2>/dev/null || true)"

# resolve last assistant text (mirror friction-bypass-advisory/chat-arthur-question-guard: inline
# fields first, then transcript_path JSONL)
last="$(printf '%s' "$raw" | python3 -c '
import json, sys
raw = sys.stdin.read()
last_text = ""
try:
    d = json.loads(raw) if raw.strip() else {}
except Exception:
    d = {}
for k in ("last_assistant_message","last_message","assistant_message","response","text","message"):
    v = d.get(k) if isinstance(d, dict) else None
    if isinstance(v, str) and v.strip():
        last_text = v; break
    if isinstance(v, dict):
        c = v.get("content")
        if isinstance(c, str) and c.strip(): last_text = c; break
        if isinstance(c, list):
            parts=[p.get("text","") for p in c if isinstance(p,dict) and p.get("type")=="text"]
            if any(parts): last_text="\n".join(parts); break
if not last_text:
    tp = d.get("transcript_path","") if isinstance(d, dict) else ""
    if tp:
        try:
            with open(tp) as f:
                for line in f:
                    line=line.strip()
                    if not line: continue
                    try: o=json.loads(line)
                    except: continue
                    if o.get("type") != "assistant": continue
                    parts=[c.get("text","") for c in o.get("message",{}).get("content",[])
                           if isinstance(c,dict) and c.get("type")=="text"]
                    if parts: last_text="\n".join(parts)
        except Exception:
            pass
sys.stdout.write(last_text)
' 2>/dev/null)"

if [ -z "$last" ]; then _tally no-text; exit 0; fi   # nothing to inspect → allow

# ★★2026-08-13: this used to be `… || echo OK`, which made【detector failed】indistinguishable from
#   【detector ran and found nothing】. Any failure — PATH, bh gate refusal, a missing registry
#   entry, a python traceback — was silently recorded as "no problem", and since the ledger only
#   writes on BLOCK, it left no trace at all. Caught while testing the new tally: run under a
#   sandbox WORK_ROOT the same input that the detector itself calls BLOCK came back OK.
#   ⇒ name the third state. An advisory that cannot tell you it is broken is not advisory, it is decorative.
verdict="$(printf '%s' "$last" | bh defer-excuse-detect 2>/dev/null)"; _drc=$?
case "$verdict" in
  OK|BLOCK) [ "$_drc" -eq 0 ] || verdict="DETECTOR-FAILED" ;;
  *)        verdict="DETECTOR-FAILED" ;;
esac
# ★counted BEFORE the branch, so the tally is the denominator for every path below.
_tally "$verdict"
if [ "$verdict" = "BLOCK" ]; then
  # log-only calibration record (advisory — NOT a block). snippet centered on the actual match span,
  # same discipline as friction-bypass-advisory.sh's own W41CalibrationOutcomeLabelingSurface fix.
  # Retention/access contract (Aster review, 2026-07-22): this log is owner=finch, same 30-day
  # convention as other BH sentinel-log surfaces; Finch prunes entries older than 30 days during
  # periodic BH hygiene sweeps (manual, not cron-automated -- documented here rather than silently
  # assumed, since no generic auto-retention nerve covers arbitrary standalone sentinel-log files).
  TS="$(date -Iseconds 2>/dev/null || echo unknown)" LOG="$LOG" DETECT="$DETECT" LOG_REDACT="$LOG_REDACT" printf '%s' "$last" | \
    TS="$(date -Iseconds 2>/dev/null || echo unknown)" LOG="$LOG" DETECT="$DETECT" LOG_REDACT="$LOG_REDACT" python3 -c '
import json, sys, os, importlib.util
text = sys.stdin.read()
CTX = 200
snip = text[:400]
try:
    spec = importlib.util.spec_from_file_location("defer_excuse_detect", os.environ["DETECT"])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    m = mod.WORKLOAD_FRAMING.search(text)
    if m:
        start = max(0, m.start() - CTX)
        end = min(len(text), m.end() + CTX)
        snip = ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")
except Exception:
    pass
# data-minimization: scrub high-confidence secret shapes before this snippet ever touches disk,
# using the canonical BH.log redaction core (same one the command sinks use). ★Owl/Aster round-2
# peer-review finding (2026-07-22, return-to-writer on this same ICD): the PREVIOUS version of this
# block fell back to the RAW un-redacted snip when redact() itself raised -- a redactor bug/crash
# would have silently reintroduced exactly the raw-secret-on-disk exposure this whole change exists
# to close (same day as the Finch.BH.CredentialExposureSettingsContainment.20260722 P0). Fail-CLOSED
# instead: any redactor load/exec failure replaces snip with a fixed safe marker, never the raw text.
# redact_ok is logged too, so a spike in redactor failures is itself visible calibration signal
# rather than a silent gap.
redact_ok = False
try:
    spec2 = importlib.util.spec_from_file_location("bh_log_redact", os.environ["LOG_REDACT"])
    mod2 = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(mod2)
    snip = mod2.redact(snip)
    redact_ok = True
except Exception:
    snip = "[redaction-unavailable: snippet withheld -- redactor failed to load/execute, raw text never written]"
rec={"ts":os.environ.get("TS","unknown"),"mode":"advisory","verdict":"BLOCK-candidate","snippet":snip,"retention_days":30,"redact_ok":redact_ok}
open(os.environ["LOG"],"a",encoding="utf-8").write(json.dumps(rec,ensure_ascii=False)+"\n")
' 2>/dev/null || true
fi
exit 0
