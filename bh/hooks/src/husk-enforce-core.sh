#!/usr/bin/env bash
# husk-enforce-core.sh — runtime-AGNOSTIC husk enforce decision (BH.Husk.CrossRuntimeEnforcement §5.1).
#
# Single source of the "what's not done" enforce decision, so the three runtime hooks (cc Stop /
# codex Stop / opencode session.idle) do NOT each re-derive it (the 3-way drift §4 warns against).
# Each runtime hook is a thin I/O shell: resolve agent + runtime-specific input → call THIS core →
# emit runtime-specific output (cc {"decision":"block"} / codex {"continue":false} / opencode idle-flag).
#
# SCOPE (Arthur 2026-07-31, supersedes the active-WPT advisory portion of P-finch-396 Q1=A):
# ENFORCE-blocking = inbox-unread>0 OR independently-actionable active-WPT>0 OR checkup-DUE.
# Rows whose stage says blocked/holding/deferred/awaiting are excluded PER ROW; one genuine blocker therefore
# cannot contaminate unrelated runnable rows and turn the whole adventure into a false terminal state.
# Report-reflex / block-state guards / re-block-guard stay in each runtime SHELL —
# they are block-CADENCE concerns (stateful, runtime-timing), not the runtime-agnostic decision.
#
# Usage:
#   husk-enforce-core.sh <agent>        → JSON {agent, active_wpt, inbox_unread, checkup_due,
#                                                block, inbox_reason, checkup_q, advisory}
#   husk-enforce-core.sh --self-test    → PASS/FAIL (no live mutation)
#
# Faithful extraction of husk-stop-hook.sh's GATE-1 (inbox) + GATE-2 (checkup) + advisory computation
# (lines 104-137 there); same canonical queries (tsv $7=status $8=owner stage-blocked exclusion; inbox
# '^## [' headers). fail-open: any error → empty reasons (never fabricate a block).
set -uo pipefail
WORK="${WORK_ROOT:-<WORK_ROOT>}"
TSV="$WORK/.bh/sentinel-state/aster-active-plans.tsv"
CHECKUP="$WORK/.bh/scripts/bh-checkup.py"

# active WPT for an agent — consume the same context-aware projection as WAG,
# Seats, Aster, inspect, and agent-mirror.  This keeps pending/working rows,
# structured conditions, typed effects, structural parents, and blocker-carrier
# stages on one contract; the CLI is read-only and fails closed to zero.
_active_wpt() {
  [ -f "$TSV" ] || { echo 0; return; }
  python3 "$WORK/.bh/scripts/wpt/actionability.py" \
    --path "$TSV" --agent "$1" --mode count 2>/dev/null || echo 0
}
# inbox unread = count of '^## [' message headers. Identical to husk-stop-hook.sh _inbox_unread (grep -c
# prints "0" + exit1 on empty → capture value, no `|| echo 0` double-print).
_inbox_unread() {
  local f="$WORK/.bh/inbox/$1/inbox.md" n
  [ -f "$f" ] || { echo 0; return; }
  n="$(grep -c '^## \[' "$f" 2>/dev/null)"; echo "${n:-0}"
}

# core decision for <agent> → echoes JSON. Pure read (checkup `tick` is a read-only DUE probe).
husk_enforce_core() {
  local agent; agent="$(printf '%s' "$1" | tr 'A-Z' 'a-z')"
  local aw iu checkup_q="" checkup_due=0 inbox_reason="" actionable_reason="" advisory=""
  aw="$(_active_wpt "$agent")"; iu="$(_inbox_unread "$agent")"
  # checkup DUE? (bh-checkup tick exit 0 = DUE this round). questionnaire text when due.
  if [ -f "$CHECKUP" ] && BH_BARE_NERVE_SILENT=1 python3 "$CHECKUP" tick "$agent" >/dev/null 2>&1; then
    checkup_due=1
    checkup_q="$(BH_BARE_NERVE_SILENT=1 python3 "$CHECKUP" questionnaire "$agent" 2>/dev/null)"
  fi
  [ "${iu:-0}" -gt 0 ] && inbox_reason="• inbox 有 ${iu} 則未讀/未清 → 逐條讀完處理並 archive（禁框成 noise 默默略過；真 noise 寫 ICD）。"
  [ "${aw:-0}" -gt 0 ] && actionable_reason="• 有 ${aw} 個逐列判定為可推進的 active WPT(owner=$agent)：一個真 blocker 不得汙染其他獨立工作；逐項推進到 done，或只把真的受阻項標 blocked/route 後再停。"
  local block=0
  # GATE-1 inbox / independently-actionable WPT 一律 block; GATE-2 checkup 只在「有其他工作」時 block —
  # idle 0/0(inbox=0 且 active_wpt=0)不跳 checkup(沒做事沒 friction 可報; Arthur 2026-06-15「都是0個就不用跳了」)。
  if [ "${iu:-0}" -gt 0 ] || [ "${aw:-0}" -gt 0 ]; then block=1
  elif [ "$checkup_due" = "1" ] && [ "${aw:-0}" -gt 0 ]; then block=1; fi
  AGENT="$agent" AW="${aw:-0}" IU="${iu:-0}" CD="$checkup_due" BLK="$block" \
    INBOX_R="$inbox_reason" ACTION_R="$actionable_reason" ADV="$advisory" CQ="$checkup_q" WORK="$WORK" python3 -c '
import json,os,random,datetime,pathlib
agent=os.environ["AGENT"]; aw=int(os.environ["AW"]); iu=int(os.environ["IU"])
block=os.environ["BLK"]=="1"; advisory=os.environ["ADV"]
# IdlePickRotation (finch-425 Q1=A integrate-422Q3 / Q2=B random / Q3=A rate-limit): idle 0/0 (no
# inbox, no active WPT, not blocking) → suggest ONE self-directed rotation task. random-WITHOUT-
# replacement per-agent cycle (a picked task is not repeated until the cycle exhausts then resets);
# timestamp rate-limit; per-agent enabled flag (seat UI toggle) in the state file. fail-open: ANY
# error → no pick (never break the husk decision). BH_IDLE_PICK_RATE_SEC overrides cooldown; .OFF via
# enabled=false. State: .bh/sentinel-state/idle-pick/<agent>.json {enabled,remaining,last_pick_ts}.
idle_pick=""
if iu==0 and aw==0 and not block:
  try:
    TASKS={"forage":"forage：自己 scope 的論文/repo/blog 廣掃找有意思的 → 小發現合併單 ICD",
           "dream":"dream：觀察記憶 dream/代謝 cycle 輸出（潛意識背景任務）",
           "metabolism":"代謝：整理自己 scope 的 memory leaves + 三書 drift 校正",
           "survey":"問卷：self-reflection(concerns/friction/suggestions/risks) → STANDING 素材"}
    RATE=int(os.environ.get("BH_IDLE_PICK_RATE_SEC","1800"))
    sf=pathlib.Path(os.environ["WORK"])/".bh"/"sentinel-state"/"idle-pick"/(agent+".json")
    st=json.loads(sf.read_text()) if sf.exists() else {}
    if st.get("enabled",True):
      now=datetime.datetime.now(datetime.timezone.utc); last=st.get("last_pick_ts"); ok=True
      if last:
        try: ok=(now-datetime.datetime.fromisoformat(last)).total_seconds()>=RATE
        except Exception: ok=True
      if ok:
        rem=[t for t in (st.get("remaining") or list(TASKS)) if t in TASKS] or list(TASKS)
        pick=random.choice(rem); rem.remove(pick)
        st["remaining"]=rem; st["last_pick_ts"]=now.isoformat(); st.setdefault("enabled",True)
        sf.parent.mkdir(parents=True,exist_ok=True); sf.write_text(json.dumps(st,ensure_ascii=False))
        idle_pick="• idle（inbox+WPT 皆 0）→ 輪抽一項自我推進："+TASKS[pick]+"（不想做可略過）"
  except Exception: idle_pick=""
if idle_pick and not advisory: advisory=idle_pick
print(json.dumps({
  "agent":agent,"active_wpt":aw,"inbox_unread":iu,
  "checkup_due":os.environ["CD"]=="1","block":block,
  "inbox_reason":os.environ["INBOX_R"],"actionable_reason":os.environ["ACTION_R"],"advisory":advisory,
  "checkup_q":os.environ["CQ"],"idle_pick":idle_pick,
},ensure_ascii=False))'
}

if [ "${1:-}" = "--self-test" ]; then
  fail=0
  out="$(husk_enforce_core finch 2>/dev/null)"; rc=$?
  [ $rc -eq 0 ] && printf '%s' "$out" | python3 -c 'import json,sys;d=json.load(sys.stdin);assert set(("agent","active_wpt","inbox_unread","checkup_due","block","inbox_reason","actionable_reason","advisory","checkup_q","idle_pick"))<=set(d)' 2>/dev/null \
    && echo "PASS core(finch) emits valid JSON schema (incl idle_pick)" || { echo "FAIL core json (rc=$rc out=$out)"; fail=1; }
  # block iff inbox_unread>0 OR active_wpt>0 — blocked siblings were already excluded per row.
  printf '%s' "$out" | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["block"]==(d["inbox_unread"]>0 or d["active_wpt"]>0)' 2>/dev/null \
    && echo "PASS block == (inbox>0 or independently-actionable active_wpt>0)" || { echo "FAIL block invariant"; fail=1; }
  # synthetic empty agent → no block, empty reasons
  out2="$(husk_enforce_core __selftest_noagent__ 2>/dev/null)"
  printf '%s' "$out2" | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["active_wpt"]==0 and d["inbox_unread"]==0' 2>/dev/null \
    && echo "PASS empty-agent zero counts" || { echo "FAIL empty-agent"; fail=1; }
  # finch-424 Q1=C SubstantialMarkerExemption: a tag~substantial active WPT must be excluded from active_wpt.
  _st_tsv="$(mktemp)"
  printf '# id\tparent\tlabel\tstage\tc\tt\tstatus\towner\tw\ta\tcr\tap\tev\tg\tr\ttag\n' > "$_st_tsv"
  printf 'STA\tp\tl\tactive\t\t\tactive\t__sttest__\tw\ta\t\t\t\t\t\t\n' >> "$_st_tsv"
  printf 'STB\tp\tl\tactive\t\t\tactive\t__sttest__\tw\ta\t\t\t\t\t\tsubstantial\n' >> "$_st_tsv"
  _st_n="$(TSV="$_st_tsv" _active_wpt __sttest__)"; rm -f "$_st_tsv"
  [ "$_st_n" = "1" ] && echo "PASS substantial-tagged WPT excluded (2 active, 1 substantial → 1)" || { echo "FAIL substantial exclusion (got '$_st_n' want 1)"; fail=1; }
  # One blocked sibling cannot excuse an independent actionable row.
  _pi_tsv="$(mktemp)"
  printf '# id\tparent\tlabel\tstage\tc\tt\tstatus\towner\tw\ta\tcr\tap\tev\tg\tr\ttag\n' > "$_pi_tsv"
  printf 'PIA\tp\tl\tblocked-on-Arthur\t\t\tactive\t__peritem__\tw\ta\t\t\t\t\t\t\n' >> "$_pi_tsv"
  printf 'PIB\tp\tl\timplementation\t\t\tactive\t__peritem__\tw\ta\t\t\t\t\t\t\n' >> "$_pi_tsv"
  _pi_out="$(TSV="$_pi_tsv" husk_enforce_core __peritem__ 2>/dev/null)"; rm -f "$_pi_tsv"
  printf '%s' "$_pi_out" | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["active_wpt"]==1 and d["block"] and "一個真 blocker" in d["actionable_reason"]' 2>/dev/null \
    && echo "PASS per-item actionability: 1 blocked sibling + 1 runnable row → block on the runnable row" || { echo "FAIL per-item actionability"; fail=1; }
  # IdlePickRotation: idle 0/0 synthetic agent → idle_pick populated + folded into advisory; state persists.
  _ip_agent="__idlepicktest__"; _ip_sf="$WORK/.bh/sentinel-state/idle-pick/$_ip_agent.json"; rm -f "$_ip_sf"
  _ip_out="$(BH_IDLE_PICK_RATE_SEC=0 husk_enforce_core "$_ip_agent" 2>/dev/null)"
  printf '%s' "$_ip_out" | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["idle_pick"] and d["advisory"]==d["idle_pick"] and not d["block"]' 2>/dev/null \
    && echo "PASS idle 0/0 → idle_pick populated + folded into advisory" || { echo "FAIL idle_pick populate"; fail=1; }
  # without-replacement: each pick removes from remaining (rate=0 forces pick each call)
  BH_IDLE_PICK_RATE_SEC=0 husk_enforce_core "$_ip_agent" >/dev/null 2>&1
  _ip_rem="$(python3 -c 'import json;print(len(json.load(open("'"$_ip_sf"'"))["remaining"]))' 2>/dev/null)"
  [ -n "$_ip_rem" ] && [ "$_ip_rem" -le 3 ] && echo "PASS without-replacement state persists (remaining=$_ip_rem ≤3 after picks)" || { echo "FAIL without-replacement (rem=$_ip_rem)"; fail=1; }
  # rate-limit: after a pick (last_pick_ts=now), a default-rate call is suppressed (no new pick)
  _ip_rl="$(husk_enforce_core "$_ip_agent" 2>/dev/null | python3 -c 'import json,sys;print("1" if not json.load(sys.stdin)["idle_pick"] else "0")' 2>/dev/null)"
  [ "$_ip_rl" = "1" ] && echo "PASS rate-limit suppresses immediate re-pick (default 1800s)" || { echo "FAIL rate-limit (got '$_ip_rl')"; fail=1; }
  # disabled flag (seat UI off) → no pick even when idle
  python3 -c 'import json;json.dump({"enabled":False},open("'"$_ip_sf"'","w"))' 2>/dev/null
  _ip_off="$(BH_IDLE_PICK_RATE_SEC=0 husk_enforce_core "$_ip_agent" 2>/dev/null | python3 -c 'import json,sys;print("1" if not json.load(sys.stdin)["idle_pick"] else "0")' 2>/dev/null)"
  [ "$_ip_off" = "1" ] && echo "PASS disabled flag (seat toggle off) → no pick" || { echo "FAIL disabled flag (got '$_ip_off')"; fail=1; }
  rm -f "$_ip_sf"
  [ $fail -eq 0 ] && { echo "SELF-TEST: ALL PASS"; exit 0; } || { echo "SELF-TEST: FAIL"; exit 1; }
fi

[ -n "${1:-}" ] || { echo "usage: husk-enforce-core.sh <agent> | --self-test" >&2; exit 2; }
husk_enforce_core "$1"
