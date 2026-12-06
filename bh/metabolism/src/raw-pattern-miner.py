#!/usr/bin/env python3
"""raw 指令樣式探勘（PO-Heron r1542；Arthur 11-25 11:16 WB「應該如何改進metabolism 才能主動發現可優化之工作路徑 並將其自動化」）。
讀 .bh/sentinel-log/bh-bare-audit.jsonl（bh raw／bh bare 的每一次）與 bh-routed.jsonl（bh <cmd> 的每一次），
把指令正規化成「樣式」（前兩個詞＋把路徑、數字、雜湊換成佔位），依次數排序，列出重複最多、還沒有 nerve 的樣式。
用法：raw-pattern-miner.py [--days 7] [--top 25] [--json OUT]
輸出：每個樣式的次數、席位數、例子；次數≥20 且席位≥2 的標 NERVE_CANDIDATE（下一步：交 nerve owner 做成 bh <nerve>）。"""
import json, re, sys, time, argparse, collections as C
from pathlib import Path
ap=argparse.ArgumentParser(); ap.add_argument('--days',type=float,default=7); ap.add_argument('--top',type=int,default=25); ap.add_argument('--json'); a=ap.parse_args()
W=Path.home()/'Work'; cut=time.time()-a.days*86400
def norm(cmd):
    c=re.sub(r"'[^']*'|\"[^\"]*\"","<s>",cmd); c=re.sub(r"(/[\w.\-@&]+)+","<path>",c)
    c=re.sub(r"\b[0-9a-f]{12,64}\b","<sha>",c); c=re.sub(r"\b\d+\b","<n>",c)
    t=c.split(); return " ".join(t[:2]) if t else "?"
def ts(s):
    try: return time.mktime(time.strptime(s[:19],"%Y-%m-%dT%H:%M:%S"))-time.timezone
    except Exception: return 0
import importlib.util as _iu
def _hn(cmd):
    # 已在 bare-nerve-patterns.yaml 有對應 nerve 的樣式：回 severity；代謝時新做好的 nerve 把樣式以 blocker 登記進去，bh bare 就會攔（Arthur 11-25 13:2x；PO-Heron r1543）
    try:
        sp=_iu.spec_from_file_location('bnc',str(W/'.bh/scripts/po/bare-nerve-check.py')); mod=_iu.module_from_spec(sp); sp.loader.exec_module(mod)
        e=mod.check(cmd,W); return e.get('severity') if e else None
    except Exception: return None
stat={}
for src in ('bh-bare-audit.jsonl','bh-routed.jsonl'):
    f=W/'.bh/sentinel-log'/src
    if not f.exists(): continue
    with f.open(errors='ignore') as fh:
        for line in fh:
            try: d=json.loads(line)
            except ValueError: continue
            if ts(str(d.get('ts','')))<cut: continue
            cmd=str(d.get('cmd') or d.get('args') or '')
            k=(src.split('.')[0],norm(cmd)); s=stat.setdefault(k,{'n':0,'actors':C.Counter(),'ex':cmd[:120]})
            s['n']+=1; s['actors'][str(d.get('actor','?'))]+=1
rows=sorted(({'src':k[0],'pattern':k[1],'n':v['n'],'actors':len(v['actors']),'top_actor':v['actors'].most_common(1)[0][0],'example':v['ex'],
             'has_nerve':_hn(v['ex']),'candidate':v['n']>=20 and len(v['actors'])>=2 and k[0]=='bh-bare-audit' and not _hn(v['ex'])} for k,v in stat.items()),key=lambda r:-r['n'])
tot={s:sum(r['n'] for r in rows if r['src']==s) for s in ('bh-bare-audit','bh-routed')}
print(json.dumps({'days':a.days,'totals':tot,'patterns':len(rows),'candidates':sum(r['candidate'] for r in rows)},ensure_ascii=False))
for r in rows[:a.top]: print(json.dumps(r,ensure_ascii=False))
if a.json: Path(a.json).write_text(json.dumps(rows,ensure_ascii=False,indent=1))
