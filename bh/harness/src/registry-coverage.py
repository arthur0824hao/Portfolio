#!/usr/bin/env python3
"""registry-coverage — 物件註冊表覆蓋檢查（PO-Heron r1561）。

來源：Arthur 2026-11-26 09:2x「要管 全都要管  體內file都要被註冊  體外也要打掃乾淨」、11:4x「確實 rule base更好 就這麼做吧」。
做法：rule base——註冊表每條 pattern 涵蓋一群路徑；掃 Work 的頂層、Project/*、.bh/*（深度 1–2），
沒被任何 pattern、git 追蹤或 repo_root_allow 涵蓋的就是不合規。只讀。
用法：registry-coverage.py [--json]
"""
import fnmatch, json, os, re, subprocess, sys
from pathlib import Path
import yaml
W = Path(os.environ.get('WORK_ROOT') or Path.home() / 'Work')
reg = yaml.safe_load((W / '.bh/registry/objects.yaml').read_text(encoding='utf-8'))
def expand(p):
    m = re.search(r'\{([^}]*)\}', p)
    return [p] if not m else [x for alt in m.group(1).split(',') for x in expand(p[:m.start()] + alt + p[m.end():])]
pats = [(x, e['id']) for e in reg['entries'] if not str(e.get('pattern', '')).startswith('<') for x in expand(str(e['pattern']))]
allow = set(reg.get('repo_root_allow') or [])
def covered(rel):
    if rel in allow: return 'repo_root_allow'
    for p, i in pats:
        base = p.split('/**')[0].rstrip('/')
        if rel == base or fnmatch.fnmatch(rel, base) or fnmatch.fnmatch(rel + '/x', p) or (rel.startswith(base + '/') and '*' not in base) or base.startswith(rel + '/'):
            return i
    return None
tracked = set()
try:
    out = subprocess.run(['git', '-C', str(W), 'ls-files'], capture_output=True, text=True, timeout=120).stdout
    for l in out.splitlines():
        parts = l.split('/')
        tracked.add(parts[0]); tracked.add('/'.join(parts[:2]))
except Exception:
    pass
SKIP = {'.git'}
rows = []
def scan(base_rel, depth):
    base = W / base_rel if base_rel else W
    try: ents = sorted(os.scandir(base), key=lambda e: e.name.lower())
    except OSError: return
    for e in ents:
        if e.name in SKIP: continue
        rel = (base_rel + '/' + e.name) if base_rel else e.name
        rid = covered(rel) or ('git' if rel in tracked else None)
        rows.append({'path': rel, 'dir': e.is_dir(follow_symlinks=False), 'rule': rid})
        if depth > 1 and e.is_dir(follow_symlinks=False) and not rid:
            scan(rel, depth - 1)
scan('', 1); scan('Project', 1); scan('.bh', 1)
seen = {}
for r in rows: seen[r['path']] = r
rows = list(seen.values())
bad = [r for r in rows if not r['rule']]
if '--json' in sys.argv:
    print(json.dumps({'total': len(rows), 'uncovered': len(bad), 'rows': rows}, ensure_ascii=False, indent=1))
else:
    for r in bad: print('UNCOVERED', r['path'] + ('/' if r['dir'] else ''))
    print('REGISTRY_COVERAGE', 'PASS' if not bad else 'FAIL', f'{len(rows) - len(bad)}/{len(rows)}')
