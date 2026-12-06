#!/usr/bin/env python3
"""memory-tier-inject — emit role_bundle (L1) + CS always-set (curated full + index) for a role.

359 (Arthur 全 A 放行) 的 injector 核心：把 4 層 compositional 注入的 L1(role_bundle) + CS-always-set
emit 成 markdown，供 persona-inject.sh 在 SessionStart append。本檔是 STANDALONE + FAIL-OPEN：
任何讀取/parse 失敗 → emit 空 + exit 0（絕不破壞 SessionStart，與 persona-inject 其他 block 同紀律）。

用法: memory-tier-inject.py <role>        # role = 任一 live agent name (見 bh_agents.agent_names SSoT)
wiring(已落地): persona-inject.sh 在 persona block 後以 python3 呼叫本檔 append（須 python3，bash 無法跑 .py → 靜默 fail-open 無注入）。

ALWAYS_SET / PROTECTED 單一 source-of-truth = Project/BH-skills/skills/system/skill-system-bh-cns/registry/knowledge/cs-always-set.yaml
(Woodpecker-4 Q4=A)。本檔與 cs-inject-budget-dryrun.py 皆 _load_cs_always_set() 讀該 yaml；yaml 缺失才
fall back 到 code 內建清單。改清單改 yaml 一處即兩側同步（不再手動雙 hardcode 同步）。
"""
import sys
from pathlib import Path

WORK = Path(__import__("os").environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
CS = WORK / "Project/BH-skills/skills/system/skill-system-bh-cns/registry/knowledge/common_sense.yaml"
ROLE_BUNDLES = WORK / "Project/BH-skills/skills/system/skill-system-bh-cns/registry/consciousness/role_bundles.yaml"

# ALWAYS_SET / PROTECTED 單一 source-of-truth = cs-always-set.yaml (Woodpecker-4 Q4=A, Finch 2026-07-04)。
# 原本 memory-tier-inject + cs-inject-budget-dryrun 各自 hardcode → 手動同步已 drift(PROTECTED 3條 vs 4條)。
def _load_cs_always_set() -> tuple:
    _fb_always = ["language-format-selection-criteria", "cs-language-selection-by-layer",
                  "terminology-command", "glossary-query-first",
                  "status-wording-no-await-arthur",
                  "completion-reply-route-and-arthur-thread", "forage-download-wall-arthur-assist",
                  "use-taiwan-time-with-arthur", "comms-body-special-char-via-file"]
    _fb_prot = ["offensive-tool-authorized-use-gating", "所有實驗必須遵守-ep-experiment-gene-規範",
                "arthur-directive-conflict-requires-confirmation", "comms-body-special-char-via-file"]
    try:
        import yaml as _y
        _d = _y.safe_load((WORK / "Project/BH-skills/skills/system/skill-system-bh-cns/registry/knowledge/cs-always-set.yaml").read_text(encoding="utf-8")) or {}
        return (list(_d.get("always_set") or _fb_always), list(_d.get("protected") or _fb_prot))
    except Exception:
        return (_fb_always, _fb_prot)


ALWAYS_SET, PROTECTED = _load_cs_always_set()


def main() -> int:
    role = (sys.argv[1] if len(sys.argv) > 1 else "").strip().lower()
    if not role or role == "unknown":
        return 0
    try:
        import yaml
    except Exception:
        return 0
    out = []
    # L1: role_bundle
    try:
        rb = yaml.safe_load(ROLE_BUNDLES.read_text(encoding="utf-8")) or {}
        bundle = (rb.get("bundles", {}) or {}).get(role)
        if bundle:
            klass = bundle.get("consciousness_class", "")
            role_desc = bundle.get("role", "")
            organs = ", ".join(map(str, bundle.get("organs", []) or []))
            out.append(f"### Role bundle — {role} ({klass})")
            if role_desc:
                out.append(f"{role_desc}")
            if organs:
                out.append(f"organs: {organs}")
            out.append("")
    except Exception:
        pass
    # CS always-set (full) + index (title-only)
    try:
        doc = yaml.safe_load(CS.read_text(encoding="utf-8")) or {}
        entries = doc.get("entries", []) or []
        by_id = {e.get("id"): e for e in entries}
        prot = set(PROTECTED)
        always_present = [i for i in ALWAYS_SET if i in by_id]
        # Woodpecker-4 Q3+Q4 block — role-scoped injection (Finch 2026-07-04; design:
        # Project/BH-skills/skills/system/skill-system-bh-cns/docs/role-scoped-weighted-cs-injection.design.md §2/§5-step1)。
        # entry.applicable_roles 明列本 role → 也 full-inject(beyond ALWAYS_SET)。backward-compat:
        # 無 applicable_roles 的 entry 不受影響。dedup 保序。budget-cap(weight rank)=後續 step(weight 未populate)。
        role_scoped = []
        _seen = set(always_present)
        for e in entries:
            eid = e.get("id")
            if eid and role in (e.get("applicable_roles") or []) and eid not in _seen:
                _seen.add(eid); role_scoped.append(eid)
        present = always_present + role_scoped
        # budget-cap (design §2; Finch 2026-07-04): CS full-inject 內容 bytes 超 cap → trim role_scoped tail。
        # ★floor(對齊 SoT/mem33082): ALWAYS_SET + present 內的 protected 永不 trim; 只砍非-protected 的 role_scoped。
        # trimmed 自動落 index(present 除外)。cap 預設寬鬆(broad populate 才逼近的 ceiling), env BH_CS_FULL_BUDGET 可調。
        # weight-rank 砍序=後續 step(weight 未 populate; 現由尾往前砍)。
        def _clen(_i):
            _e = by_id.get(_i, {})
            return len(("- **[%s]** %s — %s" % (_i, str(_e.get("title", "")).strip(), str(_e.get("content", "")).strip())).encode("utf-8"))
        _budget = int(__import__("os").environ.get("BH_CS_FULL_BUDGET", "16000"))
        _total = sum(_clen(_i) for _i in present); _trimmed = 0
        while _total > _budget:
            _victim = next((x for x in reversed(present) if x in role_scoped and x not in prot), None)
            if _victim is None:
                break  # 剩的都是 ALWAYS_SET 或 protected floor, 不砍
            present.remove(_victim); _total -= _clen(_victim); _trimmed += 1
        if present:
            _rs_kept = len(present) - len(always_present)
            _lbl = f"{len(always_present)} always" + (f" + {_rs_kept} role-scoped" if _rs_kept else "") + (f", {_trimmed} trimmed→index (budget {_budget}B)" if _trimmed else "")
            out.append(f"### CommonSense always-set ({_lbl})")
            for i in present:
                e = by_id[i]
                lock = " 🔒protected" if i in prot else ""
                title = str(e.get("title", "")).strip()
                content = str(e.get("content", "")).strip()
                out.append(f"- **[{i}]{lock}** {title} — {content}")
            out.append("")
        idx = [e.get("id") for e in entries if e.get("id") and e.get("id") not in set(present)]
        if idx:
            out.append(f"### CS index (title-only, {len(idx)} more — `bh memory search` for full)")
            for i in idx:
                out.append(f"- [{i}] {str(by_id[i].get('title','')).strip()}")
            out.append("")
    except Exception:
        pass
    if out:
        print("## 🧠 Memory-tier inject (role_bundle L1 + CS always-set)\n")
        print("\n".join(out))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)  # fail-open: never break SessionStart
