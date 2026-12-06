#!/usr/bin/env python3
"""Seat status table for a PO (ROOT-PO-Heron-7; Arthur 2026-12-01 16:49 drift:
「你不知道所有席位狀況因為Finch標為disable」). Lists every registered seat with: state (on / stall / idle /
disable / retired), who covers a disabled seat, last activity, unread count, last thread to this PO.
Writes Obsidian.BH:agent/<PO>/SEATS.md and prints STALL / DISABLE lines for worktime and the Endstate.
Disable and its cover come from the PO's Plan thread-stall.json disable map (Arthur's judgement only); retired from the registry."""
import json, sys, time
from pathlib import Path
WORK = Path.home() / 'Work'
PO = sys.argv[1] if len(sys.argv) > 1 else 'PO-Heron'
# 停用名單唯一來源：本席 Plan/thread-stall.json 的 disable（PR-197：解封或停用同一步改名單）。
# 不在程式裡另寫一份；Harness GLOBAL 另有指派時寫在 OVERRIDE。
OVERRIDE = {'Raven': 'Merlin 代收信與基建（GLOBAL 150 行）'}
PLAN = WORK / '.bh/Thread' / ('Heron' if PO.endswith('Heron') else 'Goose') / PO / 'Plan'
try:
    STALL = json.loads((PLAN / 'thread-stall.json').read_text(encoding='utf-8'))
except (OSError, ValueError):
    STALL = {}
DISABLED = {}
for k, v in (STALL.get('disable') or {}).items():
    src = (v.get('by') or '') + ' ' + (v.get('since') or '')[:16].replace('T', ' ')
    why = v.get('quote') or v.get('rule') or v.get('why') or v.get('note') or ''
    cover = OVERRIDE.get(k) or (v.get('delegate') or v.get('successor') or '未指定，PO 收回') + ' 代作'
    if v.get('successor') and k not in OVERRIDE:
        cover += '（接手：%s）' % v['successor']
    DISABLED[k] = ((src.strip() + '｜' + why[:60]).strip('｜'), cover)
reg = json.loads((WORK / 'Obsidian/BH/Harness/current/REGISTRY/CURRENT-SEATS.json').read_text(encoding='utf-8'))
now = time.time()
def age(t):
    return '—' if not t else ('%.0f 小時' % ((now - t) / 3600))
def act(d):
    best = 0
    for sub in ('read', 'History', 'Plan', 'Plan/ROUNDS'):
        p = d / sub
        if p.is_dir():
            try:
                best = max([best, p.stat().st_mtime] + [x.stat().st_mtime for x in list(p.iterdir())[-200:]])
            except OSError:
                pass
    return best
po_dir = WORK / '.bh/Thread' / ('Heron' if PO.endswith('Heron') else 'Goose') / PO
rows = []
for kind in ('Heron', 'Goose', 'Wren', 'Agent'):
    names = reg.get(kind) or []
    names = list(names.keys()) if isinstance(names, dict) else [n if isinstance(n, str) else (n.get('id') or n.get('seat')) for n in names]
    for s in names:
        if s == PO:
            continue
        d = WORK / '.bh/Thread' / kind / s
        try:
            unread = len(list(d.glob('*.zip'))) if d.is_dir() else 0
        except OSError:
            unread = -1
        last_to_po = 0
        for sub in ('', 'read'):
            q = po_dir / sub
            if q.is_dir():
                for f in q.glob(f'{PO}-{s}-*.zip'):
                    try:
                        last_to_po = max(last_to_po, f.stat().st_mtime)
                    except OSError:
                        pass  # NAS Errno 13 on some synced zips
        a = act(d) if d.is_dir() else 0
        if s in DISABLED:
            state = 'disable'
        elif max(a, last_to_po) and (now - max(a, last_to_po)) < 86400:  # 寫信給本席也算醒著（PO-Wren 走 Drive 收件，Thread 未讀不代表沒醒）
            state = 'on'
        elif unread:
            state = 'stall'
        else:
            state = 'idle'
        src, cover = DISABLED.get(s, ('', ''))
        last = time.strftime('%m-%d %H:%M', time.localtime(last_to_po)) if last_to_po else '—'
        rows.append((kind, s, state, src, cover, age(a), unread, last))
for s, why in (reg.get('retired_seats') or {}).items():
    rows.append(('退役', s, 'retired', why[:40], '', '—', 0, '—'))
out = ['---', 'description: %s 的席位狀態表：每席開著、輪空、停用或退役，停用的由誰代作；每輪 worktime 重算' % PO, '---', '',
       '# 席位狀態（%s 產生）' % time.strftime('%Y-%m-%d %H:%M'), '',
       '| 類 | 席位 | 狀態 | 判定來源 | 代作者與範圍 | 最後動靜 | 未讀 | 最後一封寄給本席 |', '|---|---|---|---|---|---|---|---|']
for r in rows:
    out.append('| %s | %s | %s | %s | %s | %s | %s | %s |' % r)
(WORK / 'Obsidian/BH/agent' / PO / 'SEATS.md').write_text('\n'.join(out) + '\n', encoding='utf-8')
for r in rows:
    if r[2] in ('stall', 'disable'):
        print(r[2].upper(), r[1], 'unread=%s' % r[6], 'last_activity=%s' % r[5], 'last_to_po=%s' % r[7], r[4])
