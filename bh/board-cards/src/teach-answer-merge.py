#!/usr/bin/env python3
"""Merge Meta Bind answers between the two copies of a fill-in doc (non-empty wins; both set -> newer file wins).
Usage: teach-answer-merge.py <fileA> <fileB>   (PO-Heron r1325; Arthur 11-20 06:48 邊看邊填)
r1327: parse frontmatter with YAML so multi-line answers (|-) survive; r1325 line parser dropped them."""
import sys,os,yaml
def fm(p):
    s=open(p,encoding='utf-8').read(); e=s.index('\n---\n',4); return s,(yaml.safe_load(s[4:e]) or {}),e
def _str(d,v): return d.represent_scalar('tag:yaml.org,2002:str',v,style='|' if '\n' in v else None)
yaml.SafeDumper.add_representer(str,_str)
def empty(v): return v is None or v=='' or v==[]
a,b=sys.argv[1:3]
(sa,da,ea),(sb,db,eb)=fm(a),fm(b)
newer_a=os.path.getmtime(a)>=os.path.getmtime(b); changed=0
for k in dict.fromkeys(list(da)+list(db)):
    va,vb=da.get(k),db.get(k)
    v=va if (not empty(va) and (empty(vb) or newer_a)) else vb
    if v!=va or v!=vb: changed+=1
    da[k]=db[k]=v
def out(s,e,d):
    return '---\n'+yaml.safe_dump(d,allow_unicode=True,sort_keys=False,width=10**6).rstrip('\n')+s[e:]
if changed:
    open(a,'w',encoding='utf-8').write(out(sa,ea,da)); open(b,'w',encoding='utf-8').write(out(sb,eb,db))
print('merged',changed)
