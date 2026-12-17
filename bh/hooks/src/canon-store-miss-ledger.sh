#!/usr/bin/env bash
# canon-store-miss-ledger.sh — LOG-ONLY Stop hook (P-Finch-299 item-4, passive-ledger architecture).
#
# The P0: Arthur stated a canonical fact (the Fig1 anchor); I did NOT memory_store it; it was lost across
# a context boundary. IR④ (store-reflex) mandates storing it, but relies on the agent remembering. This
# is the defense-in-depth that catches the lapse: if a turn's Arthur message states canon-signal but no
# arthur-canon memory was stored that turn, append a MISS to a ledger for later review.
#
# WHY passive-ledger, NOT a blocking Stop hook (mem 23994): a Stop hook is block-or-allow; using a block
# to "remind to store" would false-positive-block turns like chat-arthur-question-guard does (fragile,
# high blast-radius). This hook NEVER blocks — it only records to a ledger; surfacing is separate
# (boot-capsule shows open-miss count). exit 0 always; fail-open on any error.
#
# Test: canon-store-miss-ledger.sh --self-test   (synthetic transcript, no settings wiring needed)
set -u
WORK="${WORK_ROOT:-<WORK_ROOT>}"
LEDGER="${BH_CANON_MISS_LEDGER:-$WORK/.bh/sentinel-state/canon-store-misses.jsonl}"

if [ "${1:-}" = "--self-test" ]; then
  tmp="$(mktemp -d)"
  tp="$tmp/t.jsonl"
  led="$tmp/ledger.jsonl"
  # case A: Arthur canon-signal + NO arthur-canon store → should log a miss
  {
    printf '%s\n' '{"type":"user","message":{"content":"我要你們以後都一律用 bh，這是 canonical 規則，直接改 bashrc"}}'
    printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"tool_use","input":{"command":"git commit -m x"}}]}}'
  } > "$tp"
  BH_CANON_MISS_LEDGER="$led" WORK_ROOT="$WORK" bash "$0" <<EOF >/dev/null 2>&1
{"transcript_path":"$tp"}
EOF
  miss_a=$(grep -c . "$led" 2>/dev/null || true)
  # case B: Arthur canon-signal + arthur-canon store present → NO miss
  : > "$led"
  {
    printf '%s\n' '{"type":"user","message":{"content":"anchor 拍板就是 fig1_architecture_CURRENT.drawio，這是 source-of-truth"}}'
    printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"tool_use","input":{"command":"bash bh-memory.sh store semantic x y arthur-canon 9"}}]}}'
  } > "$tp"
  BH_CANON_MISS_LEDGER="$led" WORK_ROOT="$WORK" bash "$0" <<EOF >/dev/null 2>&1
{"transcript_path":"$tp"}
EOF
  miss_b=$(grep -c . "$led" 2>/dev/null || true)
  # case C: WAG-pulse boilerplate (has 一律/anchor words) → skipped, NO miss
  : > "$led"
  {
    printf '%s\n' '{"type":"user","message":{"content":"WAG-PULSE agent=Finch ... directed_workset: X ... 一律 bh ... anchor"}}'
    printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"tool_use","input":{"command":"ls"}}]}}'
  } > "$tp"
  BH_CANON_MISS_LEDGER="$led" WORK_ROOT="$WORK" bash "$0" <<EOF >/dev/null 2>&1
{"transcript_path":"$tp"}
EOF
  miss_c=$(grep -c . "$led" 2>/dev/null || true)
  rm -rf "$tmp"
  pass=0
  [ "$miss_a" = "1" ] && { echo "  [PASS] A: canon-signal+no-store → miss logged"; pass=$((pass+1)); } || echo "  [FAIL] A: expected 1 miss got $miss_a"
  [ "$miss_b" = "0" ] && { echo "  [PASS] B: canon-signal+stored → no miss"; pass=$((pass+1)); } || echo "  [FAIL] B: expected 0 miss got $miss_b"
  [ "$miss_c" = "0" ] && { echo "  [PASS] C: WAG-pulse skipped → no miss"; pass=$((pass+1)); } || echo "  [FAIL] C: expected 0 miss got $miss_c"
  echo "self-test: $pass/3 passed"
  [ "$pass" = "3" ] && exit 0 || exit 1
fi

raw="$(cat 2>/dev/null || true)"
[ -n "$raw" ] || exit 0

python3 - "$LEDGER" "$raw" <<'PY' 2>/dev/null
import json, sys, re, os, datetime
ledger = sys.argv[1]
raw = sys.argv[2] if len(sys.argv) > 2 else ""
try:
    d = json.loads(raw) if raw.strip() else {}
except Exception:
    sys.exit(0)
tp = d.get("transcript_path", "") if isinstance(d, dict) else ""
if not tp or not os.path.exists(tp):
    sys.exit(0)

entries = []  # ordered (role, text, [tool-input-json])
try:
    with open(tp) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            t = o.get("type")
            if t == "user":
                c = o.get("message", {}).get("content")
                text = c if isinstance(c, str) else (
                    "\n".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
                    if isinstance(c, list) else "")
                entries.append(("user", text, []))
            elif t == "assistant":
                cmds = []
                for c in o.get("message", {}).get("content", []):
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        cmds.append(json.dumps(c.get("input", {}), ensure_ascii=False))
                entries.append(("assistant", "", cmds))
except Exception:
    sys.exit(0)

# last user turn
last_user = -1
for i, (role, _, _) in enumerate(entries):
    if role == "user":
        last_user = i
if last_user < 0:
    sys.exit(0)
user_text = entries[last_user][1] or ""

# skip WAG-pulse / pulse boilerplate (not a genuine Arthur directive)
if re.search(r'WAG-PULSE|directed_workset|active WPT 待推進|你有 \d+ 個 active WPT', user_text):
    sys.exit(0)

CANON = re.compile(r'定義|糾正|錨點|anchor|canonical|source[- ]of[- ]truth|拍板|一律|不可逆|以後都|直接改|我要你們')
sigs = CANON.findall(user_text)
if not sigs:
    sys.exit(0)

# did an arthur-canon store happen in the assistant turns after the user message?
for role, _, cmds in entries[last_user + 1:]:
    for cm in cmds:
        if "arthur-canon" in cm and "store" in cm:
            sys.exit(0)  # stored → no miss

# MISS: append to ledger (LOG-ONLY, never blocks)
try:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {"ts": ts, "signal": ",".join(sorted(set(sigs)))[:60],
           "snippet": user_text[:140].replace("\n", " "), "status": "open"}
    os.makedirs(os.path.dirname(ledger), exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
except Exception:
    pass
sys.exit(0)
PY
exit 0
