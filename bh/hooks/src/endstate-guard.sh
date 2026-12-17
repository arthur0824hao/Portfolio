#!/usr/bin/env bash
# endstate-guard.sh — Stop-hook 模組：收尾訊息必須合乎【現行】Arthur-facing 輸出契約。
#
# Arthur 2026-08-20 逐字：「**endstate呢? 一個簡單的endturn習慣我要跟你說幾次?**」
#
# ★ 為什麼這是一支 hook 而不是又一條 persona 條目
#   persona 早就寫著「endstate 必附」，memory 裡也有
#   feedback_i_marked_done_without_endstate_and_the_five_columns_would_have_refused_it
#   ——而我仍然再犯。依 persona §3b（固化層級方法論）：
#   **再犯 ≡ 固化層級不夠**，處方是把它升到 lint/hook，也就是唯一不依賴 agent 記得的那層。
#   同一天 Arthur 另一句直令講的是同一件事：
#   「agent行為如果有偏差 你都一定要RML的調harness／調整你自己的錯誤也是同理」。
#
# ══ v2 / Output-v13（2026-08-20，Work#962 comment 5347330158 relay）════════════════════════
#   Arthur-facing 輸出契約被正名了，而【這支閘原本逐字強制的是被取代的那一版】：
#     · 頂層三節 = `## 通知` / `## 讓 Arthur 做的事` / `## 讓 Arthur 轉交的`
#     · 收尾必須是【唯一一個】fenced ```text Endstate，且其後不得再有散文
#     · Endstate 內含：Endstate：<SEAT> / <Seat>：<狀態> / 斷點： / 交付物： / 觸發點：
#   v1 只認我自己發明的五欄，於是「五欄齊全但沒有 Output-v13 收尾」→ v1 放行、Arthur 退回。
#   ★一個閘放行了一封收信人當場退回的信＝它量的不是它宣稱的東西（同形狀我一個月內第三次）。
#   ⇒ v2 兩者都要：五欄留在【正文】（量測紀律，Arthur 08-20 逐字要求），Output-v13 fence 收尾。
#   兩者不衝突：欄位在 fence 之前，fence 仍是全文最後一個元素。
#
# RML
#   assumptions   收尾時最後一則 assistant 文字就是使用者看得到的交付
#   prediction    修好後：合乎 Output-v13 的回合放行；只有五欄、沒有 fence 的回合被擋
#   sensors       Stop-hook stdin 的 transcript_path（或 payload 直帶文字）
#   coverage      只看最後一則 assistant 文字；讀不到 transcript 時 fail-OPEN 並在 log 留痕
#   known_positive 完整 Output-v13 收尾（五欄在正文＋唯一 text fence 結尾）→ OK
#   known_negative ★我 08-20 這一整輪實際送出的形狀（只有五欄 ENDSTATE 區塊）→ BLOCK
#                  ——這是【真流量】fixture，不是合成句；v1 對它是綠的，而 Arthur 退回了它
#   falsifier     合規回合被擋（誤報）／不合規回合放行（漏報）／fence 後有散文卻放行
#   expiry        Output-v13 再被改版時（current_control 的 Output-vNN 前進），本檔 _KEYS 要同步改
#                 ——否則它會變成一個恆綠、且逐字強制舊契約的假閘，正是 v1 的死法
#
# 契約：stdout 印 {"decision":"block","reason":"..."} 才會擋；其餘一律放行。
set -u
WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}"
LOG="${BH_ENDSTATE_GUARD_LOG:-$WORK_ROOT/.bh/sentinel-log/endstate-guard.jsonl}"
SEAT="${BH_ENDSTATE_GUARD_SEAT:-woodpecker}"
_ESCAPE='ENDSTATE_NOT_APPLICABLE'

_log(){ mkdir -p "$(dirname "$LOG")" 2>/dev/null || true; printf '%s\n' "$1" >>"$LOG" 2>/dev/null || true; }

# ── 判定器：$1=文字 → 印 OK 或 BLOCK<空白分隔的缺項> ────────────────────────────
_verdict() {
  BH_EG_SEAT="$SEAT" BH_EG_ESCAPE="$_ESCAPE" python3 - "$1" <<'PY'
import os, re, sys

text = sys.argv[1] if len(sys.argv) > 1 else ""
seat = os.environ.get("BH_EG_SEAT", "woodpecker")
escape = os.environ.get("BH_EG_ESCAPE", "ENDSTATE_NOT_APPLICABLE")

if escape in text:
    print("OK"); raise SystemExit

missing = []

# ── (1) 量測紀律五欄：可以在正文任何位置（Output-v13 沒有取消它，只是把收尾正名了）──
cols = ["query_scope", "board_generation", "runtime_commit", "runtime_dirty_count"]
for c in cols:
    if c not in text:
        missing.append(c)
if ("global" not in text) and ("owner-local" not in text):
    missing.append("global-or-owner-local")

# ── (2) Output-v13 收尾：唯一一個 ```text fence，且它是全文最後一個元素 ─────────
stripped = text.rstrip()
fences = [m.start() for m in re.finditer(r"^```", stripped, re.M)]
tail_ok = stripped.endswith("```") and len(fences) >= 2
last_open = None
if tail_ok:
    # 最後一個 fence 是收尾的 ```，它的前一個才是開頭
    open_idx = fences[-2]
    line = stripped[open_idx:stripped.find("\n", open_idx) if stripped.find("\n", open_idx) != -1 else len(stripped)]
    if line.strip() == "```text":
        last_open = open_idx
    else:
        missing.append("最後一個 fence 必須是 ```text（實得 %s）" % line.strip())
else:
    if not stripped.endswith("```"):
        missing.append("Endstate-fence-必須是全文最後一個元素(其後不得有散文)")
    else:
        missing.append("找不到成對的-fenced-text-Endstate")

body = stripped
fence_body = ""
if last_open is not None:
    fence_body = stripped[last_open:]
    body = stripped[:last_open]

    keys = ["Endstate", "斷點", "交付物", "觸發點"]
    for k in keys:
        if not re.search(r"(?m)^\s*%s\s*[：:]" % re.escape(k), fence_body):
            missing.append("Endstate內缺-%s：" % k)
    if not re.search(r"(?mi)^\s*%s\s*[：:]" % re.escape(seat), fence_body):
        missing.append("Endstate內缺-%s：<現況>" % seat)
    # 「exactly one」：整份文字只能出現一個 Endstate： 起始行
    n = len(re.findall(r"(?m)^\s*Endstate\s*[：:]", stripped))
    if n != 1:
        missing.append("Endstate-必須恰好一個(實得%d)" % n)

print("OK" if not missing else "BLOCK " + " ".join(missing))
PY
}

# ── self-test ────────────────────────────────────────────────────────────────
if [ "${1:-}" = "--self-test" ]; then
  pass=0; fail=0
  _ck(){ if [ "$1" = "$2" ]; then echo "  PASS $3"; pass=$((pass+1)); else echo "  FAIL $3 期望[$1] 實得[$2]"; fail=$((fail+1)); fi; }
  _v(){ _verdict "$1" | cut -c1-5; }

  _COLS_LINE='query_scope=owner-local / board_generation=1682 rows / global 或 owner-local=owner-local / runtime_commit=765029c57 / runtime_dirty_count=1363'
  # shellcheck disable=SC2016
  good="$(printf '## 通知\n\n%s\n\n## 讓 Arthur 做的事\n\n無。\n\n## 讓 Arthur 轉交的\n\n無。\n\n```text\nEndstate：WOODPECKER\nWoodpecker：harness 已改到 Output-v13\n斷點：bh-accp#75 未 merge\n交付物：inbox-write.sh 分節閘 23/23\n觸發點：Arthur merge #75\n```' "$_COLS_LINE")"
  # ★真流量 fixture：我 2026-08-20 這一輪【實際送出】的形狀。v1 對它是綠的。
  legacy_only="$(printf '無變化。\n\n## ENDSTATE\n\n```\n%s\n```' "$_COLS_LINE")"
  no_cols="$(printf '```text\nEndstate：WOODPECKER\nWoodpecker：x\n斷點：x\n交付物：x\n觸發點：x\n```')"
  prose_after="$(printf '%s\n\n```text\nEndstate：WOODPECKER\nWoodpecker：x\n斷點：x\n交付物：x\n觸發點：x\n```\n\n還有一句話。' "$_COLS_LINE")"
  missing_key="$(printf '%s\n\n```text\nEndstate：WOODPECKER\nWoodpecker：x\n交付物：x\n觸發點：x\n```' "$_COLS_LINE")"
  two_fences="$(printf '%s\n\n```text\nEndstate：WOODPECKER\nWoodpecker：x\n斷點：x\n交付物：x\n觸發點：x\n```\n\n```text\nEndstate：WOODPECKER\nWoodpecker：x\n斷點：x\n交付物：x\n觸發點：x\n```' "$_COLS_LINE")"
  nothing='做完了，三件都已落地並驗證。'

  _ck "OK"    "$(_verdict "$good")"          "known_positive：Output-v13 完整收尾要放行"
  _ck "BLOCK" "$(_v "$legacy_only")"         "★known_negative(真流量)：只有五欄、沒有 Output-v13 fence 要擋"
  _ck "BLOCK" "$(_v "$no_cols")"             "有 fence 但正文沒有五欄要擋"
  _ck "BLOCK" "$(_v "$prose_after")"         "★fence 之後還有散文要擋（Output-v13 逐字禁止）"
  _ck "BLOCK" "$(_v "$missing_key")"         "fence 內少一個鍵（斷點）要擋"
  _ck "BLOCK" "$(_v "$two_fences")"          "★兩個 Endstate fence 要擋（『exactly one』）"
  _ck "BLOCK" "$(_v "$nothing")"             "什麼都沒寫要擋"
  _ck "OK"    "$(_verdict "只是閒聊。$_ESCAPE：本回合沒有 durable 改動")" "明示豁免要放行"
  echo "----"; echo "endstate-guard self-test: pass=$pass fail=$fail"; [ "$fail" -eq 0 ]; exit $?
fi

# ── 主流程：解析 Stop-hook stdin，取最後一則 assistant 文字 ──────────────────────
raw="$(cat 2>/dev/null || true)"
text="$(printf '%s' "$raw" | python3 -c '
import json,sys,os
raw=sys.stdin.read()
try: d=json.loads(raw) if raw.strip() else {}
except Exception: d={}
# 1. 優先從 Stop-hook payload 提取完稿文字（Claude Code / Codex hook 帶 last_assistant_message）
for k in ("last_assistant_message","last_assistant_text","assistant_text","text","message"):
    v=d.get(k)
    if isinstance(v,str) and v.strip(): print(v); sys.exit(0)
    elif isinstance(v,dict):
        c=v.get("content")
        if isinstance(c,str) and c.strip(): print(c); sys.exit(0)
        elif isinstance(c,list):
            parts=[b.get("text","") for b in c if isinstance(b,dict) and b.get("type")=="text"]
            if any(parts): print("\n".join(parts)); sys.exit(0)
    elif isinstance(v,list):
        parts=[b.get("text","") for b in v if isinstance(b,dict) and b.get("type")=="text"]
        if any(parts): print("\n".join(parts)); sys.exit(0)

p=d.get("transcript_path") or ""
if not p or not os.path.exists(p): sys.exit(0)

# 2. 從 transcript 檔尾往回讀取最後一個回合的完稿文字（非工具前言）
def _scan(lines):
    entries=[]
    for line in lines:
        line=line.strip()
        if not line: continue
        try: entries.append(json.loads(line))
        except Exception: continue
    if not entries: return ""

    # 定位最後一個真 user 訊息（跳過 tool_result 與 isMeta）
    start=0
    for i in range(len(entries)-1, -1, -1):
        e=entries[i]
        if e.get("type")!="user": continue
        msg=e.get("message") or {}
        content=msg.get("content")
        if isinstance(content,list) and any(
                isinstance(c,dict) and c.get("type")=="tool_result" for c in content):
            continue
        if e.get("isMeta"): continue
        start=i
        break

    turn=entries[start:]
    # 在該 turn 內定位最後一個工具呼叫／結果的位置
    last_tool_idx=-1
    for i, e in enumerate(turn):
        t=e.get("type")
        m=e.get("message") or {}
        content=m.get("content") if isinstance(m,dict) else None
        if content is None: content=e.get("content")
        if t in ("tool_use","tool_result"): last_tool_idx=i
        elif isinstance(content,list):
            if any(isinstance(b,dict) and b.get("type") in ("tool_use","tool_result") for b in content):
                last_tool_idx=i

    # 尋找工具呼叫之後的 assistant 完稿文字（若無工具則為最後一則 assistant 文字）
    candidate=""
    fallback=""
    for i, e in enumerate(turn):
        t=e.get("type")
        m=e.get("message") or {}
        role=m.get("role") or t
        if t=="assistant" or role=="assistant":
            content=m.get("content") if isinstance(m,dict) else None
            if content is None: content=e.get("content")
            txt=""
            if isinstance(content,list):
                txt="\n".join(b.get("text","") for b in content if isinstance(b,dict) and b.get("type")=="text")
            elif isinstance(content,str): txt=content
            if txt.strip():
                fallback=txt
                if i > last_tool_idx: candidate=txt
    return candidate or fallback

def _tail_lines(path, nbytes):
    size=os.path.getsize(path)
    with open(path,"rb") as fb:
        if size>nbytes:
            fb.seek(size-nbytes)
            blob=fb.read()
            nl=blob.find(b"\n")
            blob=blob[nl+1:] if nl>=0 else b""   # 丟掉半截的第一行
        else:
            blob=fb.read()
    return blob.decode("utf-8","replace").splitlines()

last=""
try:
    base=int(os.environ.get("BH_EG_TAIL_BYTES","4194304"))
    for nb in (base, base*8, base*64):
        last=_scan(_tail_lines(p, nb))
        if last: break
        if nb>=os.path.getsize(p): break
except Exception: pass
print(last)
' 2>/dev/null || true)"

if [ -z "$text" ]; then
  # ★讀不到＝儀器問題，不是違規。fail-OPEN，但留痕：一個「沒跑」的閘與「跑了沒事」必須分得出來。
  _log "{\"ts\":\"$(date -u +%FT%TZ)\",\"verdict\":\"fail-open\",\"reason\":\"no assistant text resolved\"}"
  exit 0
fi

v="$(_verdict "$text")"
case "$v" in
  OK) _log "{\"ts\":\"$(date -u +%FT%TZ)\",\"verdict\":\"ok\",\"contract\":\"output-v13\"}"; exit 0;;
esac
_missing="${v#BLOCK}"
_log "{\"ts\":\"$(date -u +%FT%TZ)\",\"verdict\":\"block\",\"contract\":\"output-v13\",\"missing\":\"$(printf '%s' "$_missing" | tr -d '\"')\"}"
python3 - "$_missing" <<'PY'
import json,sys
missing=(sys.argv[1] or "").split()
reason=(
 "⛔ 收尾被擋：這一回合不合現行 Arthur-facing 輸出契約（Output-v13）。缺：" + ", ".join(missing) + "。\n"
 "Arthur 2026-08-20：「endstate呢? 一個簡單的endturn習慣我要跟你說幾次?」——"
 "這是再犯，所以它現在是一個閘，不是一條你要記得的規則。\n"
 "\n【1】正文要帶量測五欄（值要是【量出來的】，不是宣稱的）：\n"
 "  query_scope          這輪的宣稱涵蓋什麼範圍（global / owner-local，以及分母）\n"
 "  board_generation     WPT 板的世代或量測時戳＋列數\n"
 "  global 或 owner-local 這輪的收束是全域的還是只在我名下\n"
 "  runtime_commit       在跑的那棵樹的 HEAD（不是 origin/main）\n"
 "  runtime_dirty_count  該樹的未提交檔數\n"
 "\n【2】收尾要是【唯一一個】fenced text Endstate，而且它之後不得再有任何散文：\n"
 "```text\n"
 "Endstate：WOODPECKER\n"
 "Woodpecker：<整體現況／控制狀態>\n"
 "斷點：<真正的當前前沿>\n"
 "交付物：<實際產出／證據>\n"
 "觸發點：<下一個 terminal／前沿／不可再化約的 Arthur 閘>\n"
 "```\n"
 "★六格交付（diagnosed/patched/pr_open/merged/activated/live_verified）不得合併宣稱：\n"
 "  PAT 綠、文件寫好、memory 存了，都不等於 live。branch/PR/issue/carrier 存在也不是交付。\n"
 "若這回合真的不適用（純閒聊、無 durable 改動），寫 ENDSTATE_NOT_APPLICABLE 並說明理由即可放行——"
 "但『不寫』不等於『不適用』。"
)
print(json.dumps({"decision":"block","reason":reason},ensure_ascii=False))
PY
exit 0
