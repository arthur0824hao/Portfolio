#!/usr/bin/env python3
"""nerve-index-regen — 每個 session 載入的神經索引，列了 78 條。真實有 313 條。

★ICD-63 Q1=A（Arthur 已裁，而它在我這裡卡了很久）：nerve-index 從 registry 單源再生、砍 DB 中介、
 cron 週再生、超齡 immune warn。

2026-07-14，我終於去看了它：

    .bh/docs/nerve-index.md 的檔頭
        Source: DB `Work-memory.bh_nerves`      ← ★Arthur 下令要砍的那個中介
        Generated: 2026-05-19                    ← ★兩個月前
        Total: 78 active nerves

    .bh/registry/bh-subcommands.yaml            → ★313 條

★★而 `CLAUDE.md` 的 load order 第 5 條，就是這份索引。每一個意識、每一個 session，載入的都是它。
★★★235 條神經，對每一個讀索引的人來說【不存在】。而索引看起來權威、完整、有 tier 表。

這是今天那條線最大的一次現身：一份【宣告存在、而沒有人在更新】的東西，它的失敗方式是【看起來
很正常】。一個查不到自己名字的神經等於不存在（Corvus，今天早上）——而這裡有 235 條。

⇒ 單源 = registry。DB 中介砍掉。再生是冪等的。超齡會叫。

  bh nerve-index-regen [--check] [--max-age-days N]
  bh nerve-index-regen --router-digest

--check：不寫檔，只回報「索引與 registry 差了多少」。★超齡或不同步 → exit 1 + antigen（severity=warning），
         而 `bh antigen-triage` 會把它端到每個人的 `bh status` 上（一份沒有 consumer 的 antigen 是墳場）。

--router-digest（Finch.BH.HuskSessionStartRouterBudgetImplementation.20260717，Arthur P-shrike-447 Q1=A
  router-first 裁決）：額外寫一份 COMPACT digest 到 `.bh/docs/nerve-index-router-digest.md`——同一個
  registry、同一次 render 呼叫（單源，不是第二個 parser），只是輸出形狀是「owner+count 摘要 +
  `bh find-nerve` 查詢法」而非 431 條全表。full 版 `nerve-index.md` 不變、不退役（既有 consumer 如
  workbench-db-frontend.py 仍讀 full 版）；digest 版是給 SessionStart canary（`.bh/config/
  husk-router-first.enabled` 列的 agent）用的小很多的替代 segment，見 `loadout.py` 的
  `_nerve_index_segment()`。canary off 的 agent 完全不受影響——他們的 loadout 仍讀 full 版。
"""
import datetime
import json
import os
import pathlib
import subprocess
import sys

import yaml


def resolve_work_root() -> pathlib.Path:
    """Resolve the tree to (re)generate the nerve-index IN.

    ★Worktree-boundary safety (Finch.BH.NerveIndexRegenWorktreeSafety.20260716, Aster). The old default was a
    HARDCODED canonical `/Work`. `bh nerve-index-regen` routes to canonical's copy of this script, so
    `__file__` is ALWAYS canonical and cannot tell us which tree the caller stands in — meaning a run from an
    agent worktree silently rewrote the canonical index, crossing the worktree boundary and dirtying main.

    The tree is the INVOCATION context, resolved in priority order:
      1. `BH_CALLER_WORK_ROOT` captured by the native launcher, or `WORK_ROOT`
         for direct calls without that marker. An empty caller value means no
         explicit target; the launcher's operational WORK_ROOT is not the target.
      2. else the git worktree top-level of the CWD — a run from a worktree writes THAT worktree's index,
         a run from canonical writes canonical's. This is the boundary the fix restores.
      3. else FAIL-CLOSED — refuse rather than guess canonical from an unknown CWD (guessing is the bug).
    """
    env = os.environ.get("BH_CALLER_WORK_ROOT", os.environ.get("WORK_ROOT"))
    if env:
        return pathlib.Path(env).resolve()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=5)
        if top.returncode == 0 and top.stdout.strip():
            return pathlib.Path(top.stdout.strip()).resolve()
    except Exception:  # noqa: BLE001
        pass
    sys.stderr.write(
        "nerve-index-regen: WORK_ROOT unset and CWD is not inside a git worktree — refusing to guess the "
        "canonical tree (guessing is exactly the worktree-boundary bug this resolver fixes). Run from the "
        "target tree, or set WORK_ROOT explicitly.\n")
    sys.exit(3)


USAGE = "usage: bh nerve-index-regen [--check] [--router-digest] [--max-age-days N]"
if "--help" in sys.argv[1:] or "-h" in sys.argv[1:]:
    print(USAGE)
    sys.exit(0)


WORK = resolve_work_root()
REGISTRY = WORK / ".bh/registry/nerve-registry.yaml"
INDEX = WORK / ".bh/docs/nerve-index.md"
DIGEST = WORK / ".bh/docs/nerve-index-router-digest.md"
ANTIGEN = WORK / ".bh/sentinel-state/antigen/nerve-index-stale.antigen"
MAX_AGE_DEFAULT = 7


def load_registry():
    try:
        d = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        # ★A registry I cannot parse is not 「zero nerves」. That exact confusion cost this system a whole day:
        #  find-nerve said 「0 registered」 and three consciousnesses concluded a tool did not exist.
        print(f"❌ registry unreadable ({type(e).__name__}: {e}) — I will NOT regenerate the index from a file "
              f"I cannot read, and I will NOT report that there are zero nerves.", file=sys.stderr)
        sys.exit(2)
    return d.get("entries") or []


def render(entries) -> str:
    now = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    by_owner = {}
    for e in entries:
        by_owner.setdefault((e.get("owner") or "?").lower(), []).append(e)

    L = [
        "# BH Nerve Index",
        "",
        f"Source: `.bh/registry/nerve-registry.yaml` (SINGLE SOURCE) | Ownership: grouped by registry owner; this is not dispatch authority | Generated: {now}",
        f"Total: **{len(entries)}** registered nerves",
        "",
        "> ★這份檔案是【生成的】。不要手改它——改 registry，然後 `bh nerve-index-regen`。",
        ">",
        "> ★★2026-07-14：在此之前，這份索引的檔頭寫著 `Source: DB Work-memory.bh_nerves`、",
        "> `Generated: 2026-05-19`、`Total: 78 active nerves`——而 registry 裡有 313 條。",
        "> **235 條神經，對每一個讀這份索引的人來說【不存在】。而索引看起來權威、完整、有 tier 表。**",
        "> ★一個查不到自己名字的神經，等於不存在。（Corvus 2026-07-14）",
        "",
        "## 用法",
        "",
        "```",
        "bh <name>                 # 直接呼叫（★宣稱可跑就得測【廣告的這個形式】，不是 .sh 變體）",
        "bh find-nerve <keyword>   # 搜尋（registry + filesystem；比只看這份索引更全）",
        "bh nerve-index-regen      # 從 registry 重新生成這份檔案",
        "```",
        "",
        "> Workbench 面板詞彙（tab 名/術語，如 WAG／A2A／GPD／Mirror／Loadout）看不懂？先 `bh glossary <詞>`",
        "> （SoT=`terminology.yaml`；Finch.BH.AmbientGuidanceAndWbGlossaryInject.20260721），不要等 Arthur 事後解釋。",
        "",
    ]
    for owner in sorted(by_owner):
        rows = sorted(by_owner[owner], key=lambda x: x.get("name") or "")
        L.append(f"## owner={owner} ({len(rows)})")
        L.append("")
        L.append("| Nerve / registered CLI | Layer | 一句話 |")
        L.append("|---|---|---|")
        for e in rows:
            desc = (e.get("description") or "").split("。")[0].split(". ")[0]
            desc = desc.replace("|", "／")[:150]
            commands = [row.get("name") for row in e.get("cli_entries", [])
                        if isinstance(row, dict) and row.get("name")]
            label = ", ".join(f"`bh {name}`" for name in commands) or f"`{e.get('name')}`"
            L.append(f"| {label} | {e.get('computed_layer') or 'UNKNOWN'} | {desc} |")
        L.append("")
    return "\n".join(L) + "\n"


def render_digest(entries) -> str:
    """L0 router digest: name-prefix+count topic map + `bh find-nerve` pointer, NOT a full row table.

    Same source (registry), same entries as render() — deliberately not a second parser. This is the
    segment `loadout.py` substitutes for the full nerve-index on router-first-canary agents (byte
    savings: full index is tens of KB of per-nerve rows; this is topic/count bookkeeping only).

    Grouped by NAME PREFIX (token before the first '-'), not `owner:` — 92% of registry entries have no
    `owner:` field set (416/452 fall into a single '?' bucket), so an owner breakdown would tell a reader
    almost nothing. The name prefix (husk-/icd-/wpt-/dream-/...) is what's actually populated on every
    entry and gives a real sense of "what topic areas exist" before reaching for `bh find-nerve`."""
    now = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    by_prefix: dict[str, int] = {}
    for e in entries:
        name = (e.get("name") or "?").lower()
        prefix = name.split("-", 1)[0] if "-" in name else name
        by_prefix[prefix] = by_prefix.get(prefix, 0) + 1
    # long tail of one-off prefixes clutters a digest meant to stay small; fold anything below the
    # threshold into a single "其他 topic" bucket rather than listing 100+ singleton rows.
    MIN_COUNT = 3
    head = {k: v for k, v in by_prefix.items() if v >= MIN_COUNT}
    tail_n = sum(v for k, v in by_prefix.items() if v < MIN_COUNT)
    tail_topics = sum(1 for v in by_prefix.values() if v < MIN_COUNT)

    L = [
        "# BH Nerve Index — Router Digest (L0)",
        "",
        f"★COMPACT ROUTER FORM — topic/count 摘要，不是逐條表。Source: `.bh/registry/nerve-registry.yaml`"
        f" (單源，同 full index) | Generated: {now}",
        f"Total: **{len(entries)}** registered nerves across **{len(by_prefix)}** name-prefix topics.",
        "",
        "> 這是 SessionStart router-first canary 用的縮版（Finch.BH.HuskSessionStartRouterBudgetImplementation."
        "20260717，Arthur P-shrike-447 Q1=A）。要查特定神經：下面的指令，不是往下捲一張大表。完整逐條表："
        "`.bh/docs/nerve-index.md`（未變、未退役）。",
        "",
        "## 查詢",
        "",
        "```",
        "bh find-nerve <keyword>   # registry+filesystem 全文搜尋 — 找『有沒有神經做 X』最快的路",
        "bh <name>                 # 已知名字直接呼叫",
        "bh nerve-index-regen      # 重生 full index + 這份 digest（同一次 render）",
        "```",
        "",
        f"## 依名稱字首分布（≥{MIN_COUNT} 條才單獨列；其餘折進『其他』）",
        "",
        "| topic prefix | count |",
        "|---|---:|",
    ]
    for prefix in sorted(head, key=lambda k: -head[k]):
        L.append(f"| {prefix}- | {head[prefix]} |")
    if tail_topics:
        L.append(f"| （其他 {tail_topics} 個 topic，各 <{MIN_COUNT} 條） | {tail_n} |")
    L += [
        "",
        "★這份 digest 是【生成的】（同 full index 的 registry 單源）。不要手改——改 registry，"
        "然後 `bh nerve-index-regen`。",
        "",
    ]
    return "\n".join(L) + "\n"


def main(argv) -> int:
    allowed = {"--check", "--router-digest", "--max-age-days"}
    for index, arg in enumerate(argv):
        if arg in allowed or (index > 0 and argv[index - 1] == "--max-age-days"):
            continue
        print(f"{USAGE}\nunknown argument: {arg}", file=sys.stderr)
        return 2
    check = "--check" in argv
    router_digest = "--router-digest" in argv
    max_age = MAX_AGE_DEFAULT
    if "--max-age-days" in argv:
        i = argv.index("--max-age-days")
        max_age = int(argv[i + 1]) if i + 1 < len(argv) else MAX_AGE_DEFAULT

    entries = load_registry()
    fresh = render(entries)
    old = INDEX.read_text(encoding="utf-8") if INDEX.is_file() else ""

    # what does the CURRENT index actually claim?
    claimed = None
    for line in old.splitlines()[:6]:
        if "Total:" in line:
            claimed = "".join(c for c in line if c.isdigit())
            break
    age_days = None
    if INDEX.is_file():
        age_days = (datetime.datetime.now() -
                    datetime.datetime.fromtimestamp(INDEX.stat().st_mtime)).days

    # ★★2026-07-14, one minute after I shipped this. The rendered file carries `Generated: <now>` — so a
    #  fresh render NEVER equals the file on disk, `drift` is ALWAYS true, and `--check` becomes a permanent
    #  false alarm that writes an antigen on every run.
    #
    # ★And my known-negative 「再生後 --check 必須乾淨」 PASSED — only because I ran it in the SAME MINUTE,
    #  so the timestamp string happened to match. ★一個因為我跑得夠快而變綠的測試。
    #
    # ⇒ compare the CONTENT, not the timestamp. The generated line is bookkeeping, not signal.
    def _body(s: str) -> str:
        return chr(10).join(l for l in s.splitlines() if not ("| Generated:" in l and ("Source:" in l or "Owner:" in l))).strip()

    drift = (_body(old) != _body(fresh))
    stale = age_days is not None and age_days > max_age

    # --router-digest ALONE (no --check): cheap digest-only refresh, does not touch the full INDEX file
    # or its staleness bookkeeping. Same registry/entries, so it can never drift out of sync in content —
    # only in timestamp between two separate invocations (acceptable: a full regen always rewrites both).
    if router_digest and not check:
        DIGEST.parent.mkdir(parents=True, exist_ok=True)
        DIGEST.write_text(render_digest(entries), encoding="utf-8")
        print(f"✓ router digest 已從 registry 單源再生：{len(entries)} 條 across owners")
        print(f"  {DIGEST}  ({DIGEST.stat().st_size:,} B, vs full index ~{INDEX.stat().st_size if INDEX.is_file() else 0:,} B)")
        return 0

    if check:
        print("== nerve-index-regen --check ==")
        print(f"  registry 有            : {len(entries)} 條")
        print(f"  索引【宣稱】有          : {claimed or '?'} 條")
        print(f"  索引檔齡               : {age_days} 天（上限 {max_age}）")
        if drift or stale:
            gap = len(entries) - int(claimed) if (claimed or "").isdigit() else "?"
            msg = (f"nerve-index 與 registry 不同步：registry {len(entries)} 條，索引宣稱 {claimed} 條"
                   f"（差 {gap}），檔齡 {age_days} 天。★而 CLAUDE.md 的 load order 第 5 條就是這份索引——"
                   f"每一個意識、每一個 session 載入的都是它。★一條查不到自己名字的神經，等於不存在。"
                   f"修：`bh nerve-index-regen`")
            ANTIGEN.parent.mkdir(parents=True, exist_ok=True)
            ANTIGEN.write_text(json.dumps({
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "module": "nerve-index-regen", "test": "nerve-index-stale",
                "severity": "warning", "detail": msg}, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"\n  ❌ {msg}")
            print("  ★antigen 已寫入（bh antigen-triage 會把它端到 bh status 上——"
                  "一份沒有 consumer 的 antigen 是墳場）")
            return 1
        print("\n  ✓ 同步且未超齡")
        ANTIGEN.unlink(missing_ok=True)
        return 0

    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(fresh, encoding="utf-8")
    ANTIGEN.unlink(missing_ok=True)      # ★self-clearing: 修好了就把自己的 antigen 收掉
    # digest is a projection of the SAME entries — always refresh alongside the full index so a plain
    # `bh nerve-index-regen` (no flags) can never leave the router-first canary segment stale.
    DIGEST.parent.mkdir(parents=True, exist_ok=True)
    DIGEST.write_text(render_digest(entries), encoding="utf-8")
    print(f"✓ nerve-index 已從 registry 單源再生：{len(entries)} 條"
          f"（★先前宣稱 {claimed} 條，差 {len(entries) - int(claimed) if (claimed or '').isdigit() else '?'}）")
    print(f"  {INDEX}")
    print(f"  {DIGEST}  ({DIGEST.stat().st_size:,} B router digest, same registry)")
    print("  ★DB 中介（Work-memory.bh_nerves）已不再是來源。registry 是唯一真相。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
