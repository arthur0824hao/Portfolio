#!/usr/bin/env python3
"""pretool-three-book-preedit — finch-376 Q2=A (Arthur 2026-06-13 已答).

三書 pre-edit gate 從 soft-gate(P-Finch-227 persona 自檢) 升 hard-hook：
編輯一個「有三書的 body」的檔案前，查該 body 的接線書(wire-book) known_bugs；
若編輯檔命中既有 known_bug → gate(提醒先查既有 bug/fix, 優先沿用既有修法, 不另起爐灶)。

PreToolUse hook (matcher Edit|Write|MultiEdit)。
- 模式: 預設 DRYRUN(只 log would-gate 到 dryrun.jsonl, 不擋); enforce(emit permissionDecision=ask 提醒)
  需 BH_THREEBOOK_ENFORCE=1 或 .bh/config/three-book-preedit.enforce 存在。
- **FAIL-OPEN**: 任何 error/parse 失敗/找不到 → exit 0(allow)。絕不因 hook 故障擋編輯。
- staged 同 389 husk-gate: 先 dryrun 觀察 dryrun.jsonl 命中是否精準, 再升 enforce。
- kill-switch: touch .bh/config/three-book-preedit.OFF。

豁免(P-Finch-227): typo/註解/log/純文字/新檔/無三書的檔。本 hook 只在「編輯檔命中 wire-book
known_bugs prose」時才 gate(= 確實動到有已知 bug 的程式), 其餘一律放行。
"""
import json
import os
import re
import sys
from pathlib import Path


def _work():
    env = os.environ.get("WORK_ROOT")
    if env and (Path(env) / ".bh").is_dir():
        return Path(env)
    return Path("<WORK_ROOT>")


WORK = _work()
OFF = WORK / ".bh/config/three-book-preedit.OFF"
ENFORCE_CFG = WORK / ".bh/config/three-book-preedit.enforce"
DRYLOG = WORK / ".bh/sentinel-log/three-book-preedit/dryrun.jsonl"

# explicit body→wire-book map (wire-book 不在 body root 的, 如 EP 在 spec/neural/)
EXPLICIT = [
    ("Project/ExperimentPipeline/", "Project/ExperimentPipeline/spec/neural/ep.wire-book.yaml"),
    (".bh/Workbench/", ".bh/Workbench/workbench.wire-book.yaml"),
    ("Study/", "Study/books/fd.wire-book.yaml"),
]
# 註: BH 的 .bh/books/bh.wire-book.yaml 是 governance 契約書非三書(CLAUDE.md disambiguation), 不映射。


def _rel(fp):
    """edited file → repo-relative posix path; '' if outside WORK."""
    try:
        return Path(fp).resolve().relative_to(WORK).as_posix()
    except Exception:
        try:
            s = str(fp)
            return s.split("/Work/", 1)[1] if "/Work/" in s else ""
        except Exception:
            return ""


def _wire_book_for(rel):
    """map repo-relative file → its body's wire-book path (repo-relative), or None."""
    for prefix, wb in EXPLICIT:
        if rel.startswith(prefix):
            if (WORK / wb).is_file():
                return wb
            return None
    # walk-up fallback: nearest *.wire-book.yaml in an ancestor dir (catches .bh/modules/*, note/ICD, note/GPD)
    d = (WORK / rel).parent
    for _ in range(8):
        if d == WORK or not str(d).startswith(str(WORK)):
            break
        hits = sorted(d.glob("*.wire-book.yaml"))
        if hits:
            try:
                return hits[0].relative_to(WORK).as_posix()
            except Exception:
                return None
        d = d.parent
    return None


def _known_bug_hit(wb_rel, basename):
    """True if `basename` appears in the wire-book's known_bugs prose. Best-effort text scan (known_bugs
    是 free-text prose 含 file:line 引用), 不靠嚴格 YAML parse(fail-open)。"""
    try:
        text = (WORK / wb_rel).read_text(errors="replace")
    except Exception:
        return False, ""
    # 取 known_bugs: 之後的區塊文字, 找 basename
    if basename not in text:
        return False, ""
    # 確認 basename 出現在某個 known_bugs 區段(粗略: 該行或附近有 known_bug 語境)
    for m in re.finditer(re.escape(basename), text):
        seg = text[max(0, m.start() - 600): m.start() + 200]
        if "known_bug" in seg.lower() or "known_bugs" in text[:m.start()].rsplit("\n\n", 1)[-1].lower():
            # 抽該命中行作 reason
            line = text[text.rfind("\n", 0, m.start()) + 1: text.find("\n", m.start())]
            return True, line.strip()[:300]
    return False, ""


def main():
    # FAIL-OPEN wrapper: 任何例外 → allow
    try:
        if OFF.exists():
            return 0
        raw = sys.stdin.read()
        if not raw.strip():
            return 0
        data = json.loads(raw)
        tool = data.get("tool_name", "")
        if tool not in ("Edit", "Write", "MultiEdit"):
            return 0
        fp = (data.get("tool_input") or {}).get("file_path", "")
        if not fp:
            return 0
        rel = _rel(fp)
        if not rel:
            return 0
        wb = _wire_book_for(rel)
        if not wb:
            return 0
        basename = Path(rel).name
        hit, reason = _known_bug_hit(wb, basename)
        if not hit:
            return 0
        enforce = os.environ.get("BH_THREEBOOK_ENFORCE") == "1" or ENFORCE_CFG.exists()
        if not enforce:
            # dryrun: log would-gate, allow
            try:
                DRYLOG.parent.mkdir(parents=True, exist_ok=True)
                with open(DRYLOG, "a") as f:
                    f.write(json.dumps({"file": rel, "wire_book": wb, "basename": basename,
                                        "known_bug": reason, "mode": "dryrun-would-gate"}, ensure_ascii=False) + "\n")
            except Exception:
                pass
            return 0
        # enforce: ask the agent to confirm they've checked the known_bug + 沿用既有修法
        msg = (f"🛑 三書 pre-edit gate (finch-376 Q2): 你要編輯的 {basename} 命中 {wb} 的 known_bugs：\n"
               f"「{reason}」\n→ 先查該 body 接線書 known_bugs/chain, 優先沿用既有修法(別另起爐灶)。確認已查再 proceed。"
               f"(kill-switch: touch .bh/config/three-book-preedit.OFF)")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "ask",
                                                 "permissionDecisionReason": msg}}, ensure_ascii=False))
        return 0
    except Exception:
        return 0  # FAIL-OPEN


def _self_test():
    ck = lambda n, ok: print(f"  {'PASS' if ok else 'FAIL'} {n}")
    print("pretool-three-book-preedit --self-test")
    ck("EP file → ep.wire-book", _wire_book_for("Project/ExperimentPipeline/ep/engine/worker.py") ==
       "Project/ExperimentPipeline/spec/neural/ep.wire-book.yaml")
    ck("module file → walk-up wire-book", (_wire_book_for(".bh/modules/forage/forage-tab-gen.py") or "").endswith("forage.wire-book.yaml"))
    ck("non-body file → None", _wire_book_for("README.md") is None)
    # EP known_bug basename hit (runpod_contract.py is in EP wire-book known_bugs)
    hit, _ = _known_bug_hit("Project/ExperimentPipeline/spec/neural/ep.wire-book.yaml", "runpod_contract.py")
    ck("known_bug basename hit (runpod_contract.py)", hit)
    hit2, _ = _known_bug_hit("Project/ExperimentPipeline/spec/neural/ep.wire-book.yaml", "no_such_file_xyz.py")
    ck("non-bug file no hit", not hit2)
    print("self-test done")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(_self_test())
    sys.exit(main())
