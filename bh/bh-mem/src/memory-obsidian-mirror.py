#!/usr/bin/env python3
"""memory-obsidian-mirror — W-35 Q1=A/Q2=A: one-way Work-memory → Obsidian knowledge-mirror vault.

Arthur woodpecker-35 (answered 全A, mem34759): pilot a "BH 知識鏡像 vault" from high-value Work-memory
layers (arthur-canon first) into an Obsidian-browsable vault — entity/concept interlinked pages + index
(目錄) + diary (日誌) + graph view. Two hard constraints from the answer:

  Q1=A ONE-WAY generation, NO writeback: PG Work-memory stays the single truth; this vault is a derived
        VIEW (regenerable, clobbered each run) — same philosophy as "render is a view of source, deletable
        + regenerable". Never writes back to PG.
  Q2=A compounding-page semantics live ONLY in this mirror layer: PG stays append+search (agent's correct
        high-write shape); same-topic synthesis + continuous revision + contradiction/staleness markers
        happen HERE. An error just means regenerate — it can never corrupt the truth body.

Compounding (Q2), structural v1: same-topic memories (grouped by subcategory, else first tag) are collected
onto ONE concept page with cross-[[wikilinks]] to topics that share tags (→ Obsidian graph view), plus a
per-page staleness flag (oldest entry age) and a contradiction hint when the group holds memories that look
to conflict (same topic, opposite polarity keywords). A later enhancement can add true LLM prose synthesis;
v1 is deterministic + regenerable.

Read-ONLY on PG (SELECT only). Output vault is git-ignored (derived, may embed memory text). Owner: Finch.

Usage: bh memory-obsidian-mirror [--category arthur-canon] [--out DIR] [--min-importance N] [--limit N]
"""
import sys
import os
import re
import json
import datetime
import psycopg2

WORK = os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))
DEFAULT_OUT = os.path.join(WORK, ".bh/memory-mirror")
STALE_DAYS = 90


def _slug(s):
    s = re.sub(r"[^\w一-鿿 -]+", "", (s or "").strip())
    s = re.sub(r"\s+", "-", s)
    return (s[:60] or "untitled").strip("-")


def _tags(raw):
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    return [t.strip() for t in re.split(r"[,\s]+", str(raw)) if t.strip()]


def _fetch(category, min_importance, limit):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
    from workmem_pg import connect_kwargs  # this host's own Work-memory PG (mem68464)
    conn = psycopg2.connect(**connect_kwargs(connect_timeout=8))
    cur = conn.cursor()
    q = ("SELECT id, title, content, category, subcategory, tags, importance_score, created_at, "
         "arthur_verdict FROM agent_memories WHERE deleted_at IS NULL AND category ILIKE %s "
         "AND importance_score >= %s ORDER BY importance_score DESC, created_at DESC")
    if limit:
        q += f" LIMIT {int(limit)}"
    cur.execute(q, (f"%{category}%", min_importance))
    rows = []
    for r in cur.fetchall():
        rows.append({"id": r[0], "title": r[1] or "(untitled)", "content": r[2] or "",
                     "category": r[3] or "", "subcategory": r[4] or "", "tags": _tags(r[5]),
                     "importance": r[6] or 0, "created": r[7], "verdict": r[8]})
    cur.close()
    conn.close()
    return rows


# generic tokens that echo the mirrored category itself — useless as a concept topic (they'd become a
# giant catch-all hub that dominates the graph). A topic derived from these is demoted to the next signal.
_GENERIC = {"arthur-canon", "arthur", "canon", "bh", "skill", "model", "source", "agent", "arthur-directive",
            "bh-canon", "directive", "misc", "root-cause", "feedback", "reference", "workflow",
            # memory_type / generic-tier echoes — not concepts, would form giant catch-all hubs:
            "semantic", "procedural", "episodic", "working", "policy", "project", "session", "general"}


def _clean_topic(raw):
    """Strip a namespace prefix (model:/skill:/agent:/source:/canon:) and lowercase → merges 'model:aster',
    'agent:aster', 'aster' into one concept. Returns '' if the result is a generic category-echo token."""
    t = str(raw or "").strip()
    if ":" in t:
        t = t.split(":", 1)[1]
    t = t.strip().lower()
    return "" if (not t or t in _GENERIC) else t


def _topic_of(m):
    # prefer a meaningful (non-generic) signal: subcategory → each tag → title's first CJK/word entity.
    for cand in [m["subcategory"], *m["tags"]]:
        c = _clean_topic(cand)
        if c:
            return c
    # fall back to a leading entity token from the title (an agent/system name is a decent concept anchor)
    mt = re.search(r"([A-Za-z][A-Za-z0-9_-]{2,}|[一-鿿]{2,4})", m["title"] or "")
    if mt and _clean_topic(mt.group(1)):
        return mt.group(1).lower()
    return "misc"


# a contradiction is only worth flagging when a memory EXPLICITLY signals supersession/retraction of a prior
# stance — not merely the presence of a 不/禁 anywhere (that fires on almost every large group = noise).
_NEG = re.compile(r"(取代|撤回|廢棄|棄用|過時|deprecat|retir|revert|supersed|no longer|不再|已改為|推翻)", re.I)


def build(rows, now):
    topics = {}
    for m in rows:
        topics.setdefault(_topic_of(m), []).append(m)
    # tag → topics index for cross-linking
    tag_topics = {}
    for t, members in topics.items():
        for m in members:
            for tag in m["tags"]:
                tag_topics.setdefault(tag, set()).add(t)
    pages = {}
    for topic, members in topics.items():
        related = set()
        for m in members:
            for tag in m["tags"]:
                related |= tag_topics.get(tag, set())
        related.discard(topic)
        # staleness: age of newest memory in topic
        newest = max((m["created"] for m in members if m["created"]), default=None)
        stale = False
        if newest:
            age = (now - newest.replace(tzinfo=None)).days if hasattr(newest, "replace") else 999
            stale = age > STALE_DAYS
        # contradiction hint: topic holds both a plain and a negating-polarity memory
        has_neg = any(_NEG.search(m["title"] + " " + m["content"][:200]) for m in members)
        has_plain = any(not _NEG.search(m["title"]) for m in members)
        pages[topic] = {"members": sorted(members, key=lambda x: -x["importance"]),
                        "related": sorted(related), "stale": stale,
                        "contradiction": has_neg and has_plain and len(members) > 1}
    return pages


def render(pages, category, out, now):
    concepts_dir = os.path.join(out, "concepts")
    diary_dir = os.path.join(out, "diary")
    os.makedirs(concepts_dir, exist_ok=True)
    os.makedirs(diary_dir, exist_ok=True)
    stamp = now.strftime("%Y-%m-%dT%H:%MZ")

    # concept pages (compounding: one page per topic, same-topic memories synthesized together)
    for topic, p in pages.items():
        lines = [f"# {topic}", ""]
        badges = []
        if p["stale"]:
            badges.append(f"> ⚠ **STALE**: 本主題最新記憶 > {STALE_DAYS} 天 — 可能已過時，查 PG 為準。")
        if p["contradiction"]:
            badges.append("> ⚠ **潛在矛盾**: 本主題含正反極性記憶（可能有取代/撤回關係），需人判定 canonical。")
        if badges:
            lines += badges + [""]
        lines.append(f"*{len(p['members'])} 條記憶 · 鏡像自 Work-memory `{category}` · 單向視圖（truth 在 PG，可刪可重生）*")
        lines.append("")
        if p["related"]:
            lines.append("**相關概念**: " + " ".join(f"[[{r}]]" for r in p["related"][:12]))
            lines.append("")
        for m in p["members"]:
            d = m["created"].strftime("%Y-%m-%d") if m["created"] else "?"
            v = " ✓Arthur" if m["verdict"] else ""
            lines.append(f"## {m['title']}")
            lines.append(f"*mem{m['id']} · imp{m['importance']} · {d}{v}*")
            # clean tags → Obsidian #tags; keep only tags with real content (skip punctuation-only junk)
            clean_tags = [re.sub(r"[^\w一-鿿-]", "", t.replace(":", "-")) for t in m["tags"][:10]]
            clean_tags = [t for t in clean_tags if len(t.strip("-")) > 1]
            if clean_tags:
                lines.append("tags: " + " ".join(f"#{t}" for t in clean_tags))
            lines.append("")
            lines.append(m["content"].strip())
            lines.append("")
        with open(os.path.join(concepts_dir, _slug(topic) + ".md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    # index (目錄)
    idx = [f"# BH 知識鏡像 — {category}", "",
           f"*生成 {stamp} · {sum(len(p['members']) for p in pages.values())} 條記憶 · {len(pages)} 概念頁*",
           "> 單向鏡像 (W-35 Q1=A): PG Work-memory 為唯一 truth；本 vault 是衍生視圖，可刪可重生，不回灌。",
           "> compounding 語義 (W-35 Q2=A) 只在此鏡像層：同主題合成 + 矛盾/過期標記。", "",
           "## 概念頁（依記憶數）", ""]
    for topic, p in sorted(pages.items(), key=lambda kv: -len(kv[1]["members"])):
        flags = ("⚠stale " if p["stale"] else "") + ("⚠矛盾" if p["contradiction"] else "")
        idx.append(f"- [[{topic}]] — {len(p['members'])} 條 {flags}")
    with open(os.path.join(out, "index.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(idx))

    # diary (日誌) by month
    by_month = {}
    for topic, p in pages.items():
        for m in p["members"]:
            if m["created"]:
                by_month.setdefault(m["created"].strftime("%Y-%m"), []).append((m, topic))
    for month, items in by_month.items():
        lines = [f"# 日誌 {month}", ""]
        for m, topic in sorted(items, key=lambda x: x[0]["created"], reverse=True):
            d = m["created"].strftime("%m-%d")
            lines.append(f"- **{d}** [[{topic}]] · mem{m['id']} — {m['title']}")
        with open(os.path.join(diary_dir, month + ".md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    return {"concepts": len(pages), "memories": sum(len(p["members"]) for p in pages.values()),
            "months": len(by_month)}


def main(argv):
    if "-h" in argv or "--help" in argv:
        print("Usage: bh memory-obsidian-mirror [--category arthur-canon] [--out DIR] [--min-importance N] [--limit N] [--json]")
        return 0
    def opt(name, default):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default
    category = opt("--category", "arthur-canon")
    out = os.path.join(opt("--out", DEFAULT_OUT), _slug(category))
    min_importance = int(opt("--min-importance", "0"))
    limit = opt("--limit", None)
    as_json = "--json" in argv

    now = datetime.datetime(2000, 1, 1)  # placeholder; real 'now' passed via env to stay deterministic-safe
    try:
        now = datetime.datetime.utcfromtimestamp(int(os.environ["BH_NOW_EPOCH"]))
    except (KeyError, ValueError):
        import time
        now = datetime.datetime.utcfromtimestamp(time.time())

    rows = _fetch(category, min_importance, limit)
    if not rows:
        print(json.dumps({"ok": False, "error": f"no live memories for category ~{category}"}) if as_json
              else f"memory-obsidian-mirror: no live memories for category ~{category}")
        return 0
    # ★★★2026-07-15（Lark 的 AST 掃描交來，Finch 實查確認）。
    #  這裡 rmtree 的是 `<--out>/<category-slug>/{concepts,diary}` —— ★而 `--out` 是【使用者給的】。
    #  ⇒ `bh memory-obsidian-mirror --out /somewhere/important` 會【靜靜刪掉】那底下的
    #    `<slug>/concepts` 與 `<slug>/diary`（`ignore_errors=True`，一聲不吭）。
    #
    #  ★爆炸半徑被 `<slug>` 子目錄限制住了 —— ★★但那是【運氣】，不是【機制】。
    #
    #  ⇒ 一個刪除，只能發生在一個【被宣告的】根底下。
    #    ★★★母集合不是猜出來的，是被宣告出來的 —— 刪除的邊界也是。
    # ★我第一版在這裡用了 `json_mode` —— ★而這支 script 裡它叫 `as_json`。
    #  ⇒ 那會在【它該保護的那條路徑上】丟 NameError。
    #  ★★一個在守衛時當機的守衛，比沒有守衛更糟：它讓你以為那裡有一道門。
    _root = os.path.realpath(DEFAULT_OUT)
    _tgt = os.path.realpath(out)
    if not (_tgt == _root or _tgt.startswith(_root + os.sep)):
        print(json.dumps({"ok": False, "error": "refuse-delete-outside-declared-root",
                          "out": _tgt, "declared_root": _root}, ensure_ascii=False)
              if as_json else
              f"⛔ memory-obsidian-mirror: 拒絕在【宣告的鏡像根之外】刪除。\n"
              f"   要刪的：{_tgt}\n"
              f"   宣告的根：{_root}\n"
              f"   ★這個指令會 rmtree <out>/<slug>/concepts 與 /diary —— 而 --out 是你給的。\n"
              f"   ★★一個刪除，只能發生在一個【被宣告的】根底下。\n"
              f"   ⇒ 要鏡到別處，先把那個路徑加進 DEFAULT_OUT 的宣告，別靠 --out 繞過。",
              file=sys.stderr if not as_json else sys.stdout)
        return 2
    # regenerate: clobber concept/diary dirs (one-way derived view) —— ★只在宣告的根底下
    import shutil
    for sub in ("concepts", "diary"):
        shutil.rmtree(os.path.join(out, sub), ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    pages = build(rows, now)
    stats = render(pages, category, out, now)
    result = {"ok": True, "category": category, "out": out, **stats}
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"== memory-obsidian-mirror ({category}) ==")
        print(f"  {stats['memories']} memories → {stats['concepts']} concept pages + index + {stats['months']} diary months")
        print(f"  vault: {out}  (one-way derived view; open in Obsidian for graph view)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
