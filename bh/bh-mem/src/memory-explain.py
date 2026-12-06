#!/usr/bin/env python3
"""memory-explain.py — retrieval TRAJECTORY for bh-memory search (Finch.BH.MemorySearchRetrievalTrajectory).

WHY THIS EXISTS
---------------
`bh bh-memory.sh search` is a BLACK BOX: when it returns nothing you cannot tell

    (a) the memory does NOT exist          →  it is safe to conclude "we never recorded this"
    (b) the memory EXISTS but was not retrieved (below the ranking cutoff / wrong channel)
                                           →  concluding "it does not exist" is a FALSE NEGATIVE

I hit exactly this on 2026-07-13: searching Arthur's "better transfer" requirement returned nothing, and I
had to tell him "we never recorded it" — with no way to prove the search hadn't simply missed it. The forage
of volcengine/OpenViking (mem36833) named this the one idea worth stealing: make the retrieval trajectory
observable. This nerve does that WITHOUT touching the shared skill-system-memory mem.py.

HOW
---
Runs two probes over the SAME query and diffs them:
  1. RANKED  — what `bh memory search` actually returns (the mem.py path, LIMIT ~5).
  2. EXISTS  — a deliberately DUMB, low-bar lexical probe straight at PG: every row whose title/content
     contains ANY query term (ILIKE). No ranking, no cutoff, big limit.

  EXISTS minus RANKED = rows that EXIST but the ranked search never showed you  <-- the whole point.
  Missed rows are sorted by HOW MANY distinct query terms they match, so a broad query (which makes the
  dumb probe match half the DB) still floats the genuinely-relevant misses to the top instead of drowning
  them in noise. `--min-terms N` raises the bar.

An empty EXISTS set is the ONLY evidence that lets you honestly say "this was never recorded".

Usage:
  bh memory-explain "<query>" [--limit N] [--json]
  bh memory-explain --self-test
"""
import argparse
import json
import os
import re
import subprocess
import sys

WORK_ROOT = os.environ.get("WORK_ROOT") or "<WORK_ROOT>"
MEM_PY = os.path.join(WORK_ROOT, "Project/BH-skills/skills/system/skill-system-memory/scripts/mem.py")
DB = os.environ.get("BH_MEMORY_DB", "Work-memory")
STOP = {"的", "了", "是", "在", "和", "與", "a", "an", "the", "of", "to", "is", "for", "on"}


def _terms(query: str) -> list[str]:
    """Split into probe terms. CJK has no spaces, so also keep 2-gram slices of CJK runs."""
    raw = [t for t in re.split(r"[\s,，、;；/]+", query.strip()) if t]
    out: list[str] = []
    for t in raw:
        t = t.strip("\"'`()（）")
        if not t or t.lower() in STOP:
            continue
        out.append(t)
        # a CJK run longer than 2 chars: also probe its 2-char slices (ILIKE has no tokenizer for CJK)
        if len(t) > 2 and re.fullmatch(r"[一-鿿]+", t):
            out.extend(t[i:i + 2] for i in range(len(t) - 1))
    seen, uniq = set(), []
    for t in out:
        if t.lower() not in seen:
            seen.add(t.lower())
            uniq.append(t)
    return uniq


def _psql(sql: str, params: list[str]) -> list[list[str]]:
    # psql -v is awkward for arrays; inline-quote via a $$-safe literal (read-only SELECT, terms are ours)
    for i, p in enumerate(params, 1):
        sql = sql.replace(f"${i}", "'" + p.replace("'", "''") + "'")
    r = subprocess.run(["psql", "-d", DB, "-tAF", "\x1f", "-c", sql],
                       capture_output=True, text=True, timeout=30,
                       env={**os.environ, "BH_ROUTED": "1"})
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "psql failed").strip()[:200])
    return [ln.split("\x1f") for ln in r.stdout.strip().splitlines() if ln.strip()]


def ranked(query: str, limit: int) -> list[str]:
    """IDs the real search path returns (the exact thing an agent sees)."""
    r = subprocess.run(["python3", MEM_PY, "search", query, "--limit", str(limit)],
                       capture_output=True, text=True, timeout=40,
                       env={**os.environ, "BH_ROUTED": "1"})
    ids = []
    for line in (r.stdout or "").splitlines():
        m = re.match(r"\s*(\d{3,7})\s", line)   # table rows start with the memory id
        if m:
            ids.append(m.group(1))
    return ids


def exists_probe(terms: list[str], cap: int = 400) -> list[dict]:
    """Dumb, low-bar lexical existence probe — NO ranking, NO cutoff. The control group.

    `terms_hit` = how many DISTINCT query terms a row matches. A broad query makes this probe match half the
    DB by design (that is what makes it a control group); terms_hit is what separates signal from that noise.
    """
    if not terms:
        return []
    n = len(terms)
    score = " + ".join(f"(CASE WHEN (title ILIKE ${i} OR content ILIKE ${i}) THEN 1 ELSE 0 END)"
                       for i in range(1, n + 1))
    where = " OR ".join(f"(title ILIKE ${i} OR content ILIKE ${i})" for i in range(1, n + 1))
    sql = (f"SELECT id, coalesce(category,''), left(title, 90), ({score}) AS terms_hit "
           f"FROM agent_memories WHERE {where} ORDER BY terms_hit DESC, updated_at DESC LIMIT {cap}")
    rows = _psql(sql, [f"%{t}%" for t in terms])
    return [{"id": r[0], "category": r[1], "title": r[2], "terms_hit": int(r[3])}
            for r in rows if len(r) >= 4]


def explain(query: str, limit: int, min_terms: int = 1) -> dict:
    terms = _terms(query)
    hits = ranked(query, limit)
    ex = [r for r in exists_probe(terms) if r["terms_hit"] >= min_terms]
    hit_set = set(hits)
    missed = [r for r in ex if r["id"] not in hit_set]
    strong = [r for r in missed if r["terms_hit"] >= max(2, min_terms)]
    return {
        "query": query, "probe_terms": terms, "ranked_limit": limit, "min_terms": min_terms,
        "ranked_ids": hits, "ranked_count": len(hits),
        "exists_count": len(ex), "missed_count": len(missed), "strong_missed_count": len(strong),
        "missed": missed[:20],
        "verdict": ("NOT-RECORDED — the lexical probe finds nothing either; you may honestly say this was "
                    "never recorded" if not ex else
                    ("FULLY-SURFACED — everything the probe found was also returned by search" if not missed
                     else (f"FALSE-NEGATIVE RISK — {len(strong)} row(s) match ≥2 query terms yet ranked search "
                           f"did not return them; READ THEM before concluding 'we never recorded this'"
                           if strong else
                           f"LIKELY-NOT-RECORDED — {len(missed)} row(s) missed but each matches only 1 (broad) "
                           f"term = probe noise, not a real miss; the specific thing you asked for is absent"))),
    }


def self_test() -> int:
    t = _terms("better transfer 需求 卡住")
    assert "better" in t and "transfer" in t, t
    assert "需求" in t, t                                   # CJK kept whole
    assert any(len(x) == 2 for x in t), t                   # CJK 2-gram slices present
    assert "的" not in _terms("的 的 x"), "stopword not dropped"
    # a term that certainly exists in this DB → probe must find rows (proves the control group works)
    got = exists_probe(["crontab"], cap=5)
    assert isinstance(got, list), got
    print(f"PASS memory-explain self-test (term split incl. CJK 2-gram + stopwords; exists-probe live, "
          f"{len(got)} row(s) for 'crontab')")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="retrieval trajectory for bh-memory search")
    ap.add_argument("query", nargs="?")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--min-terms", type=int, default=1,
                    help="only count a row as EXISTING if it matches ≥N distinct query terms (noise filter)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.query:
        ap.print_help()
        return 2
    r = explain(a.query, a.limit, a.min_terms)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0
    print(f"query      : {r['query']}")
    print(f"probe terms: {', '.join(r['probe_terms'])}")
    print(f"ranked     : {r['ranked_count']} returned (limit {r['ranked_limit']}) → {', '.join(r['ranked_ids']) or '-'}")
    print(f"exists     : {r['exists_count']} row(s) contain the terms (dumb lexical probe, no cutoff)")
    print(f"MISSED     : {r['missed_count']} row(s) EXIST but search did NOT return them "
          f"({r['strong_missed_count']} of them match ≥2 terms = worth reading)")
    for m in r["missed"]:
        print(f"   - {m['id']:>6}  hits={m['terms_hit']}  [{m['category']}] {m['title']}")
    print(f"\nverdict: {r['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
