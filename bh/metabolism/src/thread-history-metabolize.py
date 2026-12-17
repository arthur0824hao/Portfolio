#!/usr/bin/env python3
"""Thread History 四步代謝工具（PO-Heron 2026-11-16，R131L74/L75）。
預設 dry-run。只有 --accepted-from 提供來源、去處與使用方驗收，且 ZIP 原件通過檢查才可搬移。--apply 時：最上層留最新 --keep 件（含保護件），其餘移 <WORK>/_to_delete/<History 相對路徑>/_to_delete/<tag>/（R131L194），並寫：
  INDEX.jsonl（每件 sha256、日期、寄件席、第一行標題；distill_to 指向保留輸出）
  GROUPS.json（寄件席×月份）
  ARTHUR-QUOTES.jsonl（萃取 Arthur 原話，標 in_harness＝在現行 Harness 找得到片段與否）
  DO-NOT-DELETE.md／RETENTION.json／PROTECTIONS.json（未完成 distill 不刪，至少保留七天）
distill 本身（把原話、決策、未結請求、持久事實寫到去處）不是本工具能代勞的，使用方另行驗收。本工具只核對輸入證據，不給刪除授權。
用法：thread-history-metabolize.py <seat_dir> [--keep 180] [--protect-from manifest.json] [--tag 20261116-CIR] [--apply]
"""
from collections import Counter
import argparse, hashlib, json, os, re, shutil, sys, time, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import todelete_root as todelete  # noqa: E402  R131L194：_to_delete 只在 Work/ 下
from datetime import datetime, timedelta
ap = argparse.ArgumentParser(); ap.add_argument('seat_dir'); ap.add_argument('--keep', type=int, default=180)
ap.add_argument('--tag', default=time.strftime('%Y%m%d') + '-history-metabolize'); ap.add_argument('--apply', action='store_true')
ap.add_argument('--harness', default='/mnt/d/Work/Obsidian/BH/Harness/current')
ap.add_argument('--protect-from', help='JSON object: protections maps top-level filenames to nonempty reason lists')
from metab_carrier import read_carrier, readback
ap.add_argument('--accepted-from',help='JSON existing handoff evidence indexed by filename. Requires source, retained output and consumer readback.')
a = ap.parse_args()
receipts=json.loads(Path(a.accepted_from).read_text(encoding="utf8")) if a.accepted_from else {}
if not isinstance(receipts,dict):ap.error("receipt index must be an object")
root=todelete.work_root().resolve()

H = Path(a.seat_dir).absolute() / 'History'; DEST = todelete.stage_of(H) / a.tag
if not H.is_relative_to(root / '.bh/Thread') or H.resolve()!=H or DEST.resolve()!=DEST or not DEST.is_relative_to(root / '_to_delete'):ap.error('expected local Work Thread History and single local quarantine')
if a.keep < 0: ap.error('--keep must not be negative')
if not a.tag or Path(a.tag).name != a.tag or a.tag in ('.', '..'): ap.error('--tag must be a single directory name')
all_items = list(H.iterdir())
items = sorted((p for p in all_items if p.name != '_to_delete'), key=lambda p: p.lstat().st_mtime, reverse=True)
protections = json.loads(Path(a.protect_from).read_text(encoding='utf-8'))['protections'] if a.protect_from else {}
if not isinstance(protections, dict) or any(Path(n).name != n or not isinstance(r, list) or not r or any(not isinstance(x, str) or not x for x in r) for n, r in protections.items()):
    ap.error('invalid protection manifest')
reasons = {}
for p in items:
    r = list(protections.get(p.name, []))
    if p.is_symlink(): r.append('symlink: preserve original entry')
    elif not p.is_file() or p.suffix != '.zip': r.append('directory or non-ZIP: outside Thread carrier cleanup')
    if r: reasons[p.name] = r
protected = [p for p in items if p.name in reasons]
eligible = [p for p in items if p.name not in reasons]
recent = eligible[:max(0, a.keep - len(protected))]
keep = protected + recent
move = eligible[len(recent):]
for p in recent: reasons[p.name] = ['newest unprotected carrier within retention budget']
norm = lambda s: re.sub(r'[\s　，。、！？?!,.…「」：:；;（）()／/\-]+', '', s)
def sha(p):
    if p.is_dir(): return None
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()
rows, quotes, groups = [], {}, {}
candidates, move = move, []
hn=None
for p in candidates:
    try:
        st=p.stat(); digest=sha(p)
        t,sender=read_carrier(p)
        out=readback(root,p,digest,receipts.get(p.name))
        if sha(p)!=digest: raise ValueError("changed during review")
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError,zipfile.BadZipFile,EOFError) as ex:
        reasons[p.name]=["held: "+(str(ex) if type(ex)==ValueError else type(ex).__name__)]
        keep.append(p); continue
    move.append(p)
    first = next((l.strip().lstrip('# ') for l in t.splitlines() if l.strip()), '')[:200]
    g = (sender, time.strftime('%Y-%m', time.localtime(st.st_mtime))); groups[g] = groups.get(g, 0) + 1
    rows.append({'name': p.name, 'group': list(g), 'size': st.st_size, 'mtime': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(st.st_mtime)),
                 'sha256': digest, 'title': first, 'distill_to': out, 'readback': receipts[p.name]['readback']})
    for q in re.findall(r'Arthur[^「\n]{0,60}「([^」]{8,400})」', t):
        if hn is None:
            hp=Path(a.harness)
            hn=norm(' '.join(f.read_text(encoding='utf8',errors='ignore') for f in hp.rglob('*') if not f.is_symlink() and f.suffix in ('.md','.json','.yaml') and f.is_file())) if hp.exists() else ''
        k = norm(q)[:40]
        if k not in quotes:
            qq = norm(q); w = 10
            hit = any(qq[j:j + w] in hn for j in range(0, max(1, len(qq) - w + 1), 3)) if len(qq) >= w else qq in hn
            quotes[k] = {'quote': q.strip(), 'first_file': p.name, 'in_harness': hit, 'count': 0}
        quotes[k]['count'] += 1
miss = sum(1 for v in quotes.values() if not v['in_harness'])
print(json.dumps({'history_top_before': len(all_items), 'history_top_excluding_quarantine': len(items),
                  'held_by_reason':dict(Counter(r[0] for r in reasons.values() if r[0].startswith("held:"))), 'keep': len(keep), 'protected': len(protected), 'move': len(move), 'groups': len(groups),
                  'arthur_quotes': len(quotes), 'quotes_not_in_harness': miss, 'apply': a.apply}, ensure_ascii=False))
if a.apply and move:
    if DEST.exists(): ap.error('destination already exists; reconcile instead of replaying apply')
    DEST.mkdir(parents=True, exist_ok=False)
    started = datetime.now().astimezone()
    (DEST / 'RETENTION.json').write_text(json.dumps({'schema': 'bh/history-quarantine/v1',
        'started_at': started.isoformat(), 'delete_not_before': (started + timedelta(days=7)).isoformat(),
        'permanent_delete_authorized': False, 'semantic_status': 'RECEIPT_BOUND_RETAINED'}, indent=2) + '\n', encoding='utf-8')
    (DEST / 'PROTECTIONS.json').write_text(json.dumps({'history_top_before': len(all_items),
        'retained': reasons, 'moved': [p.name for p in move]}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (DEST / 'INDEX.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
    (DEST / 'GROUPS.json').write_text(json.dumps({f'{x}|{y}': n for (x, y), n in sorted(groups.items())}, ensure_ascii=False, indent=1), encoding='utf-8')
    (DEST / 'ARTHUR-QUOTES.jsonl').write_text(''.join(json.dumps(v, ensure_ascii=False) + '\n' for v in quotes.values()), encoding='utf-8')
    (DEST / 'DO-NOT-DELETE.md').write_text('# 不得刪除\n本次只有可還原移存，實刪需另經 Arthur 核准。\n', encoding='utf-8')
    for p, row in zip(move, rows):
        if sha(p) != row['sha256']: raise RuntimeError(f'source changed before move: {p}')
        target = DEST / p.name
        if target.exists(): raise RuntimeError(f'quarantine target already exists: {target}')
        readback(root,p,row['sha256'],receipts[p.name])
        if p.is_symlink() or p.parent.resolve()!=H: raise RuntimeError("changed source path")
        p.rename(target)
        if sha(target) != row['sha256']: raise RuntimeError(f'quarantine SHA mismatch: {target}')
    print('history_top_after', len(list(H.iterdir())))
