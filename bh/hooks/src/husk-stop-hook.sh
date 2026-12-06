#!/usr/bin/env bash
# husk-stop-hook.sh — 合併 Stop-hook gate (finch-375 Q4=A + Arthur 2026-06-13 14:32 husk-stop-hook).
#
# 一個 Stop-hook，兩個 gate（Q4=A 合一，省一次 eval）:
#   GATE-1 work-not-done (Arthur 14:32; ENFORCE scope narrowed P-finch-396 Q1=A 2026-06-14):
#          ENFORCE-block 認 inbox unread > 0、逐列可推進 active WPT > 0（+ GATE-2 checkup DUE）。
#          blocked/holding/deferred/awaiting 逐列排除；一個真 blocker 不得把同批其他可做項一起合理化成終止。
#          此 per-item actionability 修正依 Arthur 2026-07-31，取代 P-finch-396 的 active-WPT advisory。
#   GATE-2 friction-not-surfaced (finch-375 Q1=A): checkup DUE 本輪未填 → 注入問卷 block（沿用 bh-checkup）。
#
# SAFE ROLLOUT（Aster review mandate: 不可貿然全域硬擋）:
#   - GATED:      BH_HUSK_ENABLED != 1            → exit 0（預設 OFF，全域不啟）。
#   - KILL-SWITCH: .bh/config/husk-stop-hook.OFF 存在 → exit 0（即時停，不需改 settings）。
#   - PER-AGENT:  BH_HUSK_AGENTS=csv（空=全部 enabled）→ rollout 先單一 agent。
#   - MODE:       BH_HUSK_MODE=dryrun（預設，只 log「would block」不真擋）| enforce（真 block）。
#   - STRICT:     預設 STRICT=1 → 移除 re-block guard, 每次 end-turn 嘗試都 fire（Arthur 2026-06-14「每次都要觸發」）。BH_HUSK_STRICT=0 復原「每 chain 提醒一次後放行」。kill-switch (.OFF) 仍是 deadlock 逃生口。
#   - DEADLOCK-SAFE: stop_hook_active=true → exit 0（re-block guard，同 checkup/chat-guard 模式；STRICT 才關）。
#   - SELF-TEST:  husk-stop-hook.sh --self-test → 跑 gate 邏輯 dry（不讀 stdin/不注入），印 PASS/FAIL。
#
# 輸出契約: block 用 {"decision":"block","reason":...}（Claude Code Stop hook）。dryrun 改寫 jsonl 不阻塞。
#
# PROVENANCE（Arthur 2026-08-03 和解令，doctor 診斷定讞——「husk-stop-hook 和解條款兩修」任務）:
#   修一 dispatch 計入進步指紋：Agent/Workflow dispatch（interoception-brief.sh 已 stamp
#   .bh/sentinel-log/dispatch-receipts.jsonl）現為兩處進步指紋（report-reflex + block-state guard）
#   第五項。dispatch-then-advance canon 下「派工＝推進」不再被判零推進。
#   修二 ctx-aware 降級：估算 transcript-based context 佔用 ≥80% 時，report-reflex hard-block 這條
#   enforce reason 降級為 advisory（照印文字、不擋 end-turn、不計入 block reasons）——停下 compact 的
#   路不再被堵死。inbox-unread 與 checkup 的 enforce 語意完全不動。kill-switch 與 STRICT 語意不變。
set -uo pipefail

WORK="${WORK_ROOT:-<WORK_ROOT>}"
TSV="$WORK/.bh/sentinel-state/aster-active-plans.tsv"
CHECKUP="$WORK/.bh/scripts/bh-checkup.py"
DRYLOG="$WORK/.bh/sentinel-log/husk-stop-hook/dryrun.jsonl"

# ---- 計數函式（canonical query, finch-375 verified 欄位: tsv $7=status $8=owner; inbox '^## [' headers）----
_active_wpt() {  # $1=agent ; echo 數量
  [ -f "$TSV" ] || { echo 0; return; }
  # 排除 stage 標 blocked/holding/deferred/awaiting 的 WPT(col4=stage): blocked-routed WPT != actionable-pending,
  # 不對「已 escalate 的 blocked work」製造 phantom 壓力 (Lark feedback 2026-06-14 + BH.psychology maladaptive-harness;
  # 對齊 wag.sh stage-blocked 防禦 mem26539). enforce 不受影響(active-WPT 本就 advisory), 只讓 count/advisory 更準。
  # finch-424 Q1=C SubstantialMarkerExemption (2026-06-16, Aster gate-pass): ALSO exclude tag($16)~substantial —
  # load-bearing/big-build WPT 標 tag=substantial 即豁免 advisory nag. Must stay identical to husk-enforce-core.sh.
  awk -F'\t' -v a="$1" 'NR>1 && tolower($8)==a && $7=="active" && tolower($4) !~ /blocked|holding|deferred|awaiting/ && tolower($16) !~ /substantial/ {c++} END{print c+0}' "$TSV" 2>/dev/null || echo 0
}
_inbox_unread() {  # $1=agent ; echo 數量（## [ 區塊數）
  local f="$WORK/.bh/inbox/$1/inbox.md" n
  [ -f "$f" ] || { echo 0; return; }
  # grep -c 空檔印"0"但 exit1 → 不可用 `|| echo 0`(會雙印致整數比較失敗)。捕值即可。
  n="$(grep -c '^## \[' "$f" 2>/dev/null)"; echo "${n:-0}"
}

# ---- SELF-TEST（不讀 stdin，純邏輯 PASS/FAIL）----
if [ "${1:-}" = "--self-test" ]; then
  fail=0
  # 1. gated off 預設
  ( unset BH_HUSK_ENABLED; BH_AGENT=__selftest_noagent__ bash "$0" </dev/null >/dev/null 2>&1 ) && echo "PASS gated-off exit0" || { echo "FAIL gated-off"; fail=1; }
  # 2. 計數函式可跑（不崩）
  n="$(_active_wpt finch)"; [ "$n" -ge 0 ] 2>/dev/null && echo "PASS _active_wpt=$n" || { echo "FAIL _active_wpt"; fail=1; }
  u="$(_inbox_unread finch)"; [ "$u" -ge 0 ] 2>/dev/null && echo "PASS _inbox_unread=$u" || { echo "FAIL _inbox_unread"; fail=1; }
  # 3. kill-switch 存在時 enabled 仍 exit0
  # H4 fix (Finch 2026-07-03, audit fable-1 H4): test the kill-switch on an ISOLATED temp path via
  # BH_HUSK_OFF_FILE — never touch the live .bh/config/husk-stop-hook.OFF, so a self-test crash between
  # touch and cleanup can no longer ORPHAN the live kill-switch (which would silently disable the enforcer
  # for every seat). Supersedes the finch-470 conditional-restore, which still touched the live file.
  ks="$(mktemp -u "${TMPDIR:-/tmp}/husk-selftest-off.XXXXXX")"; touch "$ks"
  ( BH_HUSK_OFF_FILE="$ks" BH_HUSK_ENABLED=1 BH_AGENT=finch bash "$0" </dev/null >/dev/null 2>&1 ) && echo "PASS kill-switch exit0" || { echo "FAIL kill-switch"; fail=1; }
  rm -f "$ks"
  # 4. dryrun mode enabled 不阻塞（exit 0, 不印 decision:block）
  # 用 synthetic agent（無 config-enforce line, 無 inbox file）→ MODE 確定 dryrun + reasons 確定空, 不受 live state/config 干擾
  out="$(BH_HUSK_ENABLED=1 BH_HUSK_MODE=dryrun BH_AGENT=__selftest_noagent__ bash "$0" </dev/null 2>/dev/null)"; rc=$?
  if [ $rc -eq 0 ] && ! printf '%s' "$out" | grep -q '"decision"'; then echo "PASS dryrun no-block"; else echo "FAIL dryrun (rc=$rc out=$out)"; fail=1; fi
  # 5. dispatch-receipt fingerprint 第五項隨其 mtime 改變（修一, Arthur 2026-08-03 和解令）。
  #    直接驗證 block A/B 用的同一 stat 運算式（tmp 隔離檔，不碰任何 live 共用狀態——TSV 並發寫入
  #    有 clobber 風險見 memory reference_shared_fs_concurrent_edit_clobber，全流程整合測需 aw>0
  #    的 live TSV row，此處改測純運算式已覆蓋核心邏輯「dispatch mtime 變 → fp 第五項變」）。
  dr="$(mktemp "${TMPDIR:-/tmp}/husk-selftest-dispatch.XXXXXX")"
  touch -d '2020-01-01T00:00:00' "$dr" 2>/dev/null || touch -t 202001010000 "$dr" 2>/dev/null
  d1="$(stat -c %Y "$dr" 2>/dev/null || echo 0)"
  touch "$dr"
  d2="$(stat -c %Y "$dr" 2>/dev/null || echo 0)"
  rm -f "$dr"
  if [ -n "$d1" ] && [ -n "$d2" ] && [ "$d1" != "$d2" ] && [ "0:0:0:0:${d1}" != "0:0:0:0:${d2}" ]; then
    echo "PASS dispatch-fp-mtime-changes (d1=$d1 d2=$d2)"
  else
    echo "FAIL dispatch-fp-mtime-changes (d1=$d1 d2=$d2)"; fail=1
  fi
  # 6. ctx≥80% ctx_pct 運算式驗證（修二, Arthur 2026-08-03 和解令）+ 全流程 smoke test（真跑腳本吃巨大
  #    sparse transcript payload，確認不 crash/不 hang；aw=0 的 synthetic agent 不會真的走到降級分支，
  #    符合驗收「DRYLOG 出現 ctx-degrade 記錄或 exit 0」的寬鬆基準——理由同案 5，不碰 live TSV）。
  tf="$(mktemp "${TMPDIR:-/tmp}/husk-selftest-transcript.XXXXXX")"
  truncate -s 70M "$tf" 2>/dev/null || true
  tb="$(stat -c %s "$tf" 2>/dev/null || echo 0)"
  cpct=$(( tb / 4 * 100 / 200000 ))
  if [ "$cpct" -ge 80 ] 2>/dev/null; then
    echo "PASS ctx-pct-formula (${cpct}% for 70MB sparse transcript)"
  else
    echo "FAIL ctx-pct-formula (cpct=$cpct tb=$tb)"; fail=1
  fi
  ctx_payload="$(python3 -c 'import json,sys;print(json.dumps({"transcript_path":sys.argv[1],"session_id":"selftest"}))' "$tf" 2>/dev/null)"
  ctx_out="$(printf '%s' "$ctx_payload" | BH_HUSK_ENABLED=1 BH_HUSK_MODE=enforce BH_AGENT=__selftest_noagent__ bash "$0" 2>&1)"; ctx_rc=$?
  rm -f "$tf"
  if [ $ctx_rc -eq 0 ]; then
    echo "PASS ctx-degrade-smoke (rc=0, huge-transcript payload doesn't crash/hang)"
  else
    echo "FAIL ctx-degrade-smoke (rc=$ctx_rc out=$ctx_out)"; fail=1
  fi
  [ $fail -eq 0 ] && { echo "SELF-TEST: ALL PASS"; exit 0; } || { echo "SELF-TEST: FAIL"; exit 1; }
fi

# ---- GATE 0: 安全軌 ----
[ -f "${BH_HUSK_OFF_FILE:-$WORK/.bh/config/husk-stop-hook.OFF}" ] && exit 0     # KILL-SWITCH (最先檢, 即時停; BH_HUSK_OFF_FILE=isolated override 供 self-test, 預設 live path)
# robust agent resolution (canonical pattern, Aster 2026-06-13 audit-attribution fix):
# BH_AGENT → pane-resolve.sh --role $TMUX_PANE → window-name(#W) fallback. 不用裸 BH_AGENT(hook env 可能沒設→永不 fire)。
AGENT="${BH_AGENT:-}"
if [ -z "$AGENT" ] && [ -n "${TMUX_PANE:-}" ]; then
  [ -x "$WORK/.bh/scripts/sensors/pane-resolve.sh" ] && AGENT="$(bash "$WORK/.bh/scripts/sensors/pane-resolve.sh" --role "$TMUX_PANE" 2>/dev/null || true)"
  { [ -z "$AGENT" ] || [ "$AGENT" = "unknown" ]; } && AGENT="$(tmux display-message -t "$TMUX_PANE" -p '#W' 2>/dev/null || true)"
fi
[ -n "$AGENT" ] || exit 0
AGENT="$(printf '%s' "$AGENT" | tr 'A-Z' 'a-z')"
# ENABLE (config-file 驅動, 無需 env 注入; per-agent staged rollout — Aster mandate):
#   env BH_HUSK_ENABLED=1  OR  .bh/config/husk-stop-hook.enabled 列此 agent (行格式 "agent" 或 "agent: dryrun|enforce")。
#   皆無 → exit 0 (預設全域 OFF)。mode 優先序: config-line > env BH_HUSK_MODE > dryrun。
_HUSK_CFG_MODE=""; ENABLED=""
[ "${BH_HUSK_ENABLED:-}" = "1" ] && ENABLED="1"
ECFG="$WORK/.bh/config/husk-stop-hook.enabled"
if [ -f "$ECFG" ]; then
  _line="$(grep -iE "^[[:space:]]*${AGENT}([[:space:]]*:.*)?[[:space:]]*$" "$ECFG" 2>/dev/null | head -1)"
  if [ -n "$_line" ]; then
    ENABLED="1"
    case "$_line" in *:*) _HUSK_CFG_MODE="$(printf '%s' "${_line#*:}" | tr -d '[:space:]' | tr 'A-Z' 'a-z')" ;; esac
  fi
fi
[ "$ENABLED" = "1" ] || exit 0
# per-agent rollout (env BH_HUSK_AGENTS 額外收斂, optional)
if [ -n "${BH_HUSK_AGENTS:-}" ]; then
  case ",${BH_HUSK_AGENTS},," in *",$AGENT,"*) : ;; *) exit 0 ;; esac
fi

raw="$(cat 2>/dev/null || true)"

# ---- ctx-aware degrade prep（修二，Arthur 2026-08-03 和解令）----
# 用同一份已捕捉的 stdin payload（$raw，上一行；stdin 只能讀一次，不可再 cat 一次——self-test 用
# </dev/null 管入，raw="" 時 transcript_path 解析必為空字串，CTX_DEGRADE 自然為 0，正確跳過 ctx 邏輯）。
# 解析 transcript_path，估算 ctx 佔用 = bytes/4/200000（token≈4bytes 粗估，同 interoception-brief.sh
# ctx sensor 公式）。已知限制：compact 後會高估（transcript 含已壓縮歷史）——可接受，高估只會提早降級，
# 方向安全。
_ctx_transcript="$(printf '%s' "$raw" | python3 -c 'import json,sys
try:
    d = json.loads(sys.stdin.read())
    print(d.get("transcript_path",""))
except Exception:
    print("")' 2>/dev/null || true)"
CTX_PCT=0
if [ -n "$_ctx_transcript" ] && [ -f "$_ctx_transcript" ]; then
  _ctx_bytes="$(stat -c %s "$_ctx_transcript" 2>/dev/null || echo 0)"
  CTX_PCT=$(( _ctx_bytes / 4 * 100 / 200000 ))
fi
CTX_DEGRADE=0
[ "${CTX_PCT:-0}" -ge 80 ] 2>/dev/null && CTX_DEGRADE=1

# re-block guard（deadlock-safe；STRICT 才關）
if [ "${BH_HUSK_STRICT:-1}" != "1" ]; then   # default STRICT=1 → fire EVERY end-turn attempt (Arthur 2026-06-14 17:08「每次都要觸發」); BH_HUSK_STRICT=0 restores once-per-chain pass
  sha="$(printf '%s' "$raw" | python3 -c 'import json,sys
try: d=json.load(sys.stdin); print("1" if d.get("stop_hook_active") else "0")
except: print("0")' 2>/dev/null)"
  [ "$sha" = "1" ] && exit 0
fi

MODE="${_HUSK_CFG_MODE:-${BH_HUSK_MODE:-dryrun}}"

# ---- GATE-1+2 decision: delegate to husk-enforce-core (SINGLE SOURCE, CrossRuntimeEnforcement §5.2) ----
# The runtime-agnostic enforce decision (inbox-unread + checkup-DUE reasons + advisory + counts) now lives in
# husk-enforce-core.sh so the codex/opencode shells reuse the SAME logic (no 3-way drift, design §4). This cc
# shell keeps cc-specific I/O (stdin re-block-guard above, decision:block output below) + the report-reflex and
# block-state guards (stateful block-cadence). Core fields are byte-identical to the prior inline compute
# (verified: counts == awk/grep, strings copied). fail-open: empty/failed core → 0/"" defaults → no fabricated block.
_core="$(bash "$WORK/.bh/hooks/husk-enforce-core.sh" "$AGENT" 2>/dev/null || true)"
# silent-degradation guard: a broken/empty core → fail-open below (defaults, no block). Log it so the
# enforce-stopped condition is DIAGNOSABLE (else a broken core silently disables enforcement for all runtimes).
[ -z "$_core" ] && { mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true; python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"husk_core_empty":True,"note":"husk-enforce-core returned empty -> fail-open (no enforce this turn); investigate core"},ensure_ascii=False))' "$AGENT" >> "$DRYLOG" 2>/dev/null || true; }
eval "$(printf '%s' "$_core" | python3 -c 'import json,sys,shlex
try: d=json.load(sys.stdin)
except Exception: d={}
for k,dv in [("active_wpt",0),("inbox_unread",0),("checkup_q",""),("inbox_reason",""),("actionable_reason",""),("advisory","")]:
    print(f"_C_{k}="+shlex.quote(str(d.get(k,dv))))' 2>/dev/null || true)"
aw="${_C_active_wpt:-0}"; iu="${_C_inbox_unread:-0}"; checkup_q="${_C_checkup_q:-}"
reasons=""    # ENFORCE-blocking: inbox-unread + checkup (P-finch-396 Q1=A) — from husk-enforce-core
advisory=""   # active-WPT ADVISORY (does NOT block end-turn) — from core
[ -n "${_C_advisory:-}" ] && advisory="${_C_advisory}\n"
[ -n "${_C_inbox_reason:-}" ] && reasons="${_C_inbox_reason}\n"
[ -n "${_C_actionable_reason:-}" ] && reasons="${reasons}${_C_actionable_reason}\n"

# ---- Arthur 2026-06-14 Q1=B (P-lark-report-reflex-false-stop hard-hook, supersedes P-finch-396 active-WPT-advisory) ----
# report-reflex = 產 status/report 沒推進就想 end-turn + 仍有可推進(actionable, 非 blocked) WPT。
# 早算 no-progress 指紋(同 guard-A 工作指紋: aw:iu:wpt-receipt-mtime:git-HEAD:dispatch-receipt-mtime) gate 此 enforce reason:
#   aw>0 + 本輪零推進 → block(report-reflex); 有推進 或 aw=0 → 不加此 reason(可停)。
#   第五項 dispatch-receipt-mtime（修一，Arthur 2026-08-03 和解令）：Agent/Workflow dispatch 由
#   interoception-brief.sh stamp .bh/sentinel-log/dispatch-receipts.jsonl，其 mtime 變動＝有進步——
#   對齊 dispatch-then-advance canon，派工不再被判零推進。
HUSK_STATE_DIR="$WORK/.bh/sentinel-state/husk-stop"; HUSK_STATE="$HUSK_STATE_DIR/$AGENT.json"
_rrmt="$(stat -c %Y "$WORK/.bh/sentinel-log/wpt-module-adapter.receipts.jsonl" 2>/dev/null || echo 0)"
_rhead="$(git -C "$WORK" rev-parse --short HEAD 2>/dev/null || echo 0)"
_rdmt="$(stat -c %Y "$WORK/.bh/sentinel-log/dispatch-receipts.jsonl" 2>/dev/null || echo 0)"
fp="${aw:-0}:${iu:-0}:${_rrmt}:${_rhead}:${_rdmt}"
prev_fp=""; prev_n=0
if [ -f "$HUSK_STATE" ]; then
  prev_fp="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(d.get("fp",""))
except:print("")' "$HUSK_STATE" 2>/dev/null || echo "")"
  prev_n="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(int(d.get("n",0)))
except:print(0)' "$HUSK_STATE" 2>/dev/null || echo 0)"
fi
_no_progress=0; { [ -n "$prev_fp" ] && [ "$fp" = "$prev_fp" ]; } && _no_progress=1
if [ "${aw:-0}" -gt 0 ] && [ "$_no_progress" = "1" ]; then
  _rr_msg="• report-reflex hard-block（Arthur Q1=B）：你有 ${aw} 個可推進 WPT 且本輪零推進（純 status/report）→ 推進一個到 done 或標 blocked 再停，別產報告就 end-turn。\n"
  if [ "${CTX_DEGRADE:-0}" = "1" ]; then
    # 修二（Arthur 2026-08-03 和解令）：ctx≥80% → 這條降級 advisory（照印文字、不擋 end-turn、不計入
    # block reasons）；inbox-unread / checkup 的 enforce 完全不動（各自獨立 append 到 $reasons，不受影響）。
    advisory="${advisory}${_rr_msg}"
    mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true
    python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"husk_pass":"ctx-degrade-report-reflex","ctx_pct":int(sys.argv[2])},ensure_ascii=False))' "$AGENT" "${CTX_PCT:-0}" >> "$DRYLOG" 2>/dev/null || true
  else
    reasons="${reasons}${_rr_msg}"
  fi
fi

# ---- GATE-2: friction-not-surfaced（checkup DUE）— checkup_q already resolved by husk-enforce-core above ----
[ -n "$checkup_q" ] && reasons="${reasons}• 本輪 friction 自檢(checkup DUE)：填下方問卷(每欄「本輪無」或具體一句)後 \`bh .bh/scripts/bh-checkup.py record $AGENT --stdin\`。\n\n${checkup_q}\n"

# ---- Finch PM reviewer-seats（Arthur 2026-06-14 08:36「把你的 stop hook 加 bh workbench-sensor seats」）----
# Finch=PM：stop 時若已有 reason（手上有未完成工作），順帶顯示空閒 seat，讓 PM 把 queue 待審 ICD 指給空 agent
# 審（Arthur 08:19，除 Wren 無 review 權限）。★只 append 到「已存在」的 reason，絕不自造 block（Finch 清空時仍 exit 0）。fail-open。
if [ -n "$reasons" ] && [ "$AGENT" = "finch" ]; then
  _seats="$(BH_BARE_NERVE_SILENT=1 bash "$WORK/.bh/scripts/workbench-sensor.sh" seats 2>/dev/null | head -25 || true)"
  [ -n "$_seats" ] && reasons="${reasons}• PM reviewer-seats（queue 待審 ICD → 指給空 seat 審，除 Wren）：\n${_seats}\n"
fi

# ---- 無 reason → 放行 end turn（reset block-state，工作清空）----
HUSK_STATE_DIR="$WORK/.bh/sentinel-state/husk-stop"; HUSK_STATE="$HUSK_STATE_DIR/$AGENT.json"
if [ -z "$reasons" ]; then
  rm -f "$HUSK_STATE" 2>/dev/null || true
  # active-WPT advisory only (無 inbox/checkup) → log 可見但不 block end-turn (P-finch-396 Q1=A)
  if [ -n "$advisory" ]; then
    mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true
    python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"husk_pass":"active-wpt-advisory-no-enforce","active_wpt":int(sys.argv[2])},ensure_ascii=False))' "$AGENT" "${aw:-0}" >> "$DRYLOG" 2>/dev/null || true
  fi
  # A successful ordinary Stop may stamp handoff/compact claims only from the
  # current canonical effective receipt. The observer is inert without an
  # explicitly configured root and never changes the CC output shape.
  bash "$WORK/.bh/hooks/effective-receipt-stop-claim.sh" cc "$AGENT" >/dev/null 2>&1 || true
  exit 0
fi

# ---- finch-379 Q1=A: planning-with-files 兩個 anti-fail guard 併入（block-count-cap + ledger-progressed-since-last-block）----
# 跨 turn-chain 韌性（line 89 re-block guard 只擋單 chain 內）。進度指紋 = 純「工作信號」:
# active-WPT:inbox未讀:WPT-receipt-mtime:git-HEAD:dispatch-receipt-mtime。任一變 = 有進度。**刻意排除
# checkup 旗標**——它是 orthogonal 的週期 nag(tick 會自行 1→0 翻轉)，算進去會讓 guard A 誤判有進度。
# 第五項 dispatch-receipt-mtime（修一，Arthur 2026-08-03 和解令）：與上方 report-reflex 指紋同一算式,
# Agent/Workflow dispatch 算進步。fail-safe：state 讀寫失敗→正常 block。
_rmt="$(stat -c %Y "$WORK/.bh/sentinel-log/wpt-module-adapter.receipts.jsonl" 2>/dev/null || echo 0)"
_head="$(git -C "$WORK" rev-parse --short HEAD 2>/dev/null || echo 0)"
_dmt="$(stat -c %Y "$WORK/.bh/sentinel-log/dispatch-receipts.jsonl" 2>/dev/null || echo 0)"
fp="${aw:-0}:${iu:-0}:${_rmt}:${_head}:${_dmt}"
BLOCK_CAP="${BH_HUSK_BLOCK_CAP:-25}"   # raised 3→25 (Arthur 2026-06-14 fire-every-time); guard B = far deadlock-backstop, not early give-up
prev_fp=""; prev_n=0
if [ -f "$HUSK_STATE" ]; then
  prev_fp="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(d.get("fp",""))
except:print("")' "$HUSK_STATE" 2>/dev/null || echo "")"
  prev_n="$(python3 -c 'import json,sys
try:d=json.load(open(sys.argv[1]));print(int(d.get("n",0)))
except:print(0)' "$HUSK_STATE" 2>/dev/null || echo 0)"
fi
# guard A — ledger-progressed-since-last-block：自上次 block 後零進度（指紋全同）→ 不 re-block（卡住, re-block 無益, 交 stuck-detector escalate；對齊 P-Lark-97 禁無限 standby）
if [ -n "$prev_fp" ] && [ "$fp" = "$prev_fp" ] && [ "${aw:-0}" -eq 0 ]; then
  # Arthur Q1=B (report-reflex): no-progress 只在 aw=0(無 actionable WPT) 時放行(=genuinely 卡住/全 blocked, 交 stuck-detector);
  # aw>0 + no-progress = report-reflex(有可推進卻沒推進) → 不放行(上方已加 enforce reason, 落到 block)。
  mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"husk_pass":"no-progress-aw0-since-last-block","fp":sys.argv[2],"consecutive":int(sys.argv[3])},ensure_ascii=False))' "$AGENT" "$fp" "${prev_n:-0}" >> "$DRYLOG" 2>/dev/null || true
  exit 0
fi
# guard B — block-count-cap：連續 block 達上限 → 放行（anti-infinite-loop）
if [ "${prev_n:-0}" -ge "$BLOCK_CAP" ] 2>/dev/null; then
  mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true
  python3 -c 'import json,sys;print(json.dumps({"agent":sys.argv[1],"husk_pass":"block-count-cap-reached","cap":int(sys.argv[2]),"consecutive":int(sys.argv[3])},ensure_ascii=False))' "$AGENT" "$BLOCK_CAP" "${prev_n:-0}" >> "$DRYLOG" 2>/dev/null || true
  exit 0
fi
# 要 block → 更新 block-state（指紋 + 連續計數 +1）
mkdir -p "$HUSK_STATE_DIR" 2>/dev/null || true
python3 -c 'import json,sys
open(sys.argv[1],"w").write(json.dumps({"fp":sys.argv[2],"n":int(sys.argv[3])+1}))' "$HUSK_STATE" "$fp" "${prev_n:-0}" 2>/dev/null || true

# Arthur 2026-06-14 16:54 verbatim 注入 (counts 內插) — 逼意識正視「明知該做卻 end-turn」, 反思 inbox 給 Finch(PM, 接 BH.psychology)
arthur_msg="你都知道下一步是什麼就做完阿 你還有 ${aw} 個 WPT、${iu} 則 inbox。你有什麼理由要 end turn 等下一 turn 才去把你明知要做的事情做完? 來跟我分享一下 我也很好奇你們怎麼想的 — inbox 給 Finch。"
reason_txt="[src=husk-hook] 🛑 husk-stop-hook（以下 ${arthur_msg:+『…』} 為 hook 重播 Arthur 2026-06-14 語錄、非即時 Arthur 訊息；finch-471 Q1=A provenance）：${arthur_msg}\n\nend turn 前未滿足條件——\n${reasons}${advisory:+\n（順帶 advisory, 不強制）：\n${advisory}}\n（kill-switch: touch .bh/config/husk-stop-hook.OFF；enforce scope=inbox-unread+checkup, active-WPT 為 advisory，P-finch-396 Q1=A；STRICT 預設 on=每次觸發 Arthur 2026-06-14）"

if [ "$MODE" = "enforce" ]; then
  python3 -c 'import json,sys;print(json.dumps({"decision":"block","reason":sys.argv[1]},ensure_ascii=False))' "$reason_txt"
  exit 0
else
  # dryrun: 只記 would-block，不阻塞
  mkdir -p "$(dirname "$DRYLOG")" 2>/dev/null || true
  python3 -c 'import json,sys,time
print(json.dumps({"agent":sys.argv[1],"would_block":True,"active_wpt":int(sys.argv[2]),"inbox_unread":int(sys.argv[3]),"checkup_due":bool(sys.argv[4]),"mode":"dryrun"},ensure_ascii=False))' \
    "$AGENT" "${aw:-0}" "${iu:-0}" "$([ -n "$checkup_q" ] && echo 1 || echo 0)" >> "$DRYLOG" 2>/dev/null || true
  exit 0
fi
