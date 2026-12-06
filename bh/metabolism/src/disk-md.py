import json, os, time
W = os.path.join(os.path.expanduser('~'), 'Work'); D = os.path.join(W, '.bh', 'TEMP', 'PO-Heron', 'disk')
rows = []
hosts = [json.load(open(os.path.join(D, h + '.json'), encoding='utf-8')) for h in ('node-a', 'node-b') if os.path.exists(os.path.join(D, h + '.json'))]
L = ['---', 'description: 各機磁碟狀況（node-a、node-b）：Obsidian 各庫含同步排除的資料夾、.bh/TEMP、冷存；PO-Heron 每輪收尾更新', '---', '', '# 各機磁碟狀況', '',
     '由 Work@node-b:.bh/scripts/po/disk.py 在各機量測（只讀）。量不完的寫「逾時」，不是 0。Arthur 12-01「你的panel加個各機磁碟狀況好了」。', '']
L += ['## 整顆磁碟', '', '| 機器 | 位置 | 總量 | 剩 | 已用 | 量測時間 |', '|---|---|---|---|---|---|']
for h in hosts:
    for k, v in h['fs'].items():
        L.append('| %s | %s | %s GB | %s GB | %s%% | %s |' % (h['host'], k, v.get('total_gb', '?'), v.get('free_gb', '?'), v.get('used_pct', '?'), h['at']))
names = []
for h in hosts:
    for k in h['dirs']:
        if k not in names: names.append(k)
L += ['', '## 資料夾', '', '| 資料夾 | ' + ' | '.join(h['host'] for h in hosts) + ' |', '|---|' + '---|' * len(hosts)]
def cell(v):
    if v is None: return '—'
    return '逾時' if v.get('gb') is None else ('%.2f GB' % v['gb'])
for k in names:
    L.append('| ' + k + ' | ' + ' | '.join(cell(h['dirs'].get(k)) for h in hosts) + ' |')
L += ['', '門檻：單一資料夾超過 5GB 且沒有登記 owner、或整顆磁碟用到 85% 以上，列進 PO-Heron 的 p&r。', '']
p = os.path.join(W, 'Obsidian', 'BH', 'agent', 'PO-Heron', 'DISK.md'); open(p, 'w', encoding='utf-8').write('\n'.join(L))
print('\n'.join(L[8:]))
