#!/usr/bin/env python3
"""bh-memory-recall.py — gam-jit multi-angle memory recall PILOT (corvus-17 GAM adoption; Finch 2026-06-11).

GAM's "Researcher iterative recall" idea, cheap-start version (no RL, no big change — Corvus rec): upgrade a
single bh-memory search into Plan -> Search&Integrate -> Reflect over the EXISTING mem.py search primitives.
  Plan      : 3 search angles — plain (trigram/fulltext) / --semantic / --auto-expand (canonical-tag expand).
  Search    : run each angle.
  Integrate : merge result ids into a unique union (dedup).
  Reflect   : rank by confidence (# angles that found an id) + report each angle's marginal contribution.
So a memory-first lookup is more thorough than one search, without RL/embeddings-backfill. PILOT, with a
verification gate (--self-test asserts multi-angle union >= single, union>0). NOT a live bh-memory replacement.

Usage: bh memory-recall <query...> [--scope all|global|project|session] [--limit N] [--self-test]
"""
import sys, os, re, subprocess, argparse

_PY_DEFAULT = "/datas/node-x/arthur0824hao/miniconda3/bin/python3"
PY = os.environ.get("BH_PYTHON") or (_PY_DEFAULT if os.path.exists(_PY_DEFAULT) else sys.executable)
_WORK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
MEM = os.path.join(_WORK, "Project", "BH-skills", "skills", "system", "skill-system-memory", "scripts", "mem.py")
ENV = {**os.environ, "SKILL_PGDATABASE": "Work-memory", "PGUSER": "arthur0824hao", "PGHOST": "localhost"}
_ROW = re.compile(r"^(\d{3,7})\s+\S+\s+\S+\s+(.{1,60})")


def plan(query):
    """Plan (cheap, no-LLM): diverse search angles from query VARIANTS, not just modes — modes of the same
    query converge (self-test showed +0 gain), so diversity comes from reformulation: full query (plain +
    semantic) + drop-one-word sub-queries to broaden recall (catch memories matching a subset of terms)."""
    words = query.split()
    angles = [("full", query, []), ("semantic", query, ["--semantic"])]
    if len(words) >= 3:
        for i in range(len(words)):
            angles.append(("drop:%s" % words[i], " ".join(words[:i] + words[i + 1:]), []))
    elif len(words) == 2:
        for w in words:
            angles.append(("term:%s" % w, w, []))
    return angles


def _search(query, scope, limit, flags):
    try:
        out = subprocess.run([PY, MEM, "search", query, "--scope", scope, "--limit", str(limit), *flags],
                             env=ENV, capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return {}
    res = {}
    for ln in out.splitlines():
        m = _ROW.match(ln)
        if m:
            res[m.group(1)] = m.group(2).strip()
    return res


def recall(query, scope, limit):
    seen = {}   # id -> [title, set(angle-names)]
    per = {}    # angle -> hit count
    for name, q, flags in plan(query):
        r = _search(q, scope, limit, flags)
        per[name] = len(r)
        for i, t in r.items():
            seen.setdefault(i, [t, set()])[1].add(name)
    return seen, per


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("query", nargs="*")
    ap.add_argument("--scope", default="project")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    query = " ".join(a.query) or ("wpt prune race" if a.self_test else "")
    if not query:
        print("Usage: bh memory-recall <query> [--scope S] [--limit N] [--self-test]", file=sys.stderr)
        sys.exit(2)

    seen, per = recall(query, a.scope, a.limit)
    union, full = len(seen), per["full"]

    if a.self_test:
        gain = union - full
        ok = union >= full and union > 0
        print("# gam-jit memory-recall self-test (verification gate) query=%r" % query)
        for n in sorted(per):
            print("  angle %-14s: %d hits" % (n, per[n]))
        print("  union (multi-angle): %d unique | single full-query: %d | multi-angle gain: +%d" % (union, full, gain))
        print("RESULT: %s (union>=full and union>0; gain>0 = variants added coverage)" % ("PASS" if ok else "FAIL"))
        sys.exit(0 if ok else 1)

    print("# bh memory-recall [multi-angle] query=%r union=%d unique (full-query %d; %d angles total)"
          % (query, union, full, len(per)))
    for i, (t, angs) in sorted(seen.items(), key=lambda kv: (-len(kv[1][1]), kv[0])):
        print("  [%d/%d] %s: %s  (%s)" % (len(angs), len(per), i, t, ",".join(sorted(angs))))


if __name__ == "__main__":
    main()
