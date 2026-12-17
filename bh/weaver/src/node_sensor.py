"""Bounded read-only capture of declared native node results from exact run roots."""
from __future__ import annotations
import base64, importlib.machinery, importlib.util, json, os, shlex, subprocess, sys, time
from .core import *
from .readpath import Lane,stamp
LANE=Lane('native-nodes',workers=2,limit=128)
COLLECTOR=r'''
import base64,hashlib,json,pathlib,sys,re
spec=json.loads(base64.b64decode(sys.argv[1]));rd=pathlib.Path(spec['run_dir']);h=spec['origin_sha256']
def sha(p):
 d=hashlib.sha256()
 with p.open('rb') as f:
  for b in iter(lambda:f.read(1048576),b''):d.update(b)
 return d.hexdigest()
p=rd/spec['origin_name'];trusted=p.is_file() and not p.is_symlink() and sha(p)==h
out={'state':'OBSERVATION_PENDING','origin_sha256':h,'run_dir':str(rd),'files':{},'coverage':[]}
def private(v):
 if isinstance(v,dict):return any((re.search(r'(?i)^(api[_-]?key|password|secret|authorization|access[_-]?token|refresh[_-]?token|private[_-]?key)$',str(k)) and bool(x)) or private(x) for k,x in v.items())
 if isinstance(v,list):return any(private(x) for x in v)
 return isinstance(v,str) and bool(re.search(r'-----BEGIN .*PRIVATE KEY-----|ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{24,}',v))
if trusted:
 roots=[rd/spec['chapter'],rd/'capsule'/spec['chapter']];budget=8388608
 for root in roots:
  if not root.is_dir() or root.is_symlink():continue
  paths=set(spec['paths']);paths.update(p.relative_to(root).as_posix() for p in (root/'results/nodes').glob('*.json'))
  pending=list(sorted(paths));done=set()
  while pending and len(done)<1000:
   rel=pending.pop(0);q=pathlib.PurePosixPath(rel)
   if rel in done or q.is_absolute() or '..' in q.parts:continue
   done.add(rel);f=root/rel
   if not f.is_file() or f.is_symlink() or any(x.is_symlink() for x in f.parents):continue
   a=f.stat()
   if a.st_size>min(1048576,budget):continue
   raw=f.read_bytes();b=f.stat()
   if (a.st_mtime_ns,a.st_size)!=(b.st_mtime_ns,b.st_size):continue
   try:v=json.loads(raw)
   except Exception:continue
   if private(v):out['coverage'].append({'path':rel,'state':'PRIVATE_FIELD_HOST_CUSTODY'});continue
   out['files'][rel]={'bytes_b64':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest()};budget-=len(raw)
   if isinstance(v,dict):
    for e in v.get('evidence',[]) if isinstance(v.get('evidence',[]),list) else []:
     if isinstance(e,dict) and isinstance(e.get('path'),str):pending.append(e['path'])
 out['state']='CAPTURED'
print(json.dumps(out))
'''

def collect(row,rd):
    from .progress_compat import canonical
    rd=P(rd);origin=P(row.get('origin') or '/__missing__');meta=package(origin)
    if meta['sha256']!=row['origin_sha256']:raise Boundary('SENSOR_ORIGIN_IDENTITY')
    import io,zipfile
    with zipfile.ZipFile(io.BytesIO(meta['raw'])) as z:l=json.loads(z.read(meta['chapter']+'/LOOM.json'))
    l,_=canonical(l);wanted=list({p for n in l['nodes'] for p in n.get('_declared_paths',[])})
    bridge=rd/'native-engine/weaver'
    pin=obj(rd/'NATIVE-CURRENTNESS.json',{})
    if not regular(bridge) or pin.get('run_pinned_sha256')!=sha(bridge):return {'state':'PIN_READBACK_PENDING','rows':[]}
    name='_bh_node_sensor_'+digest(str(rd).encode())[:16]
    loader=importlib.machinery.SourceFileLoader(name,str(bridge));spec=importlib.util.spec_from_loader(name,loader);m=importlib.util.module_from_spec(spec);sys.modules[name]=m;loader.exec_module(m)
    w,_,_,h=m.load_package(origin);coord,cr=m.coordinator_info(w);crd=m.remote_run_dir(w,h,cr);rows=[]
    for machine in w.get('machines',[]):
        route=machine.get('route',{});alias=route.get('ssh_alias')
        if not alias:continue
        tr=str(P(crd)/'targets'/machine['id']) if machine['id']==w['coordinator']['machine'] else m.remote_run_dir(w,h,route)
        request={'run_dir':tr,'origin_sha256':h,'origin_name':w['origin_package'],'chapter':meta['chapter'],'paths':wanted}
        arg=base64.b64encode(encoded(request)).decode();cmd=shlex.join(['python3','-c',COLLECTOR,arg])
        try:
            p=subprocess.run(['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=3',alias,cmd],capture_output=True,timeout=6)
            val=json.loads(p.stdout) if p.returncode==0 and len(p.stdout)<12*1024*1024 else {'state':'TRANSPORT_READBACK'}
        except Exception as exc:val={'state':'TRANSPORT_READBACK','code':type(exc).__name__}
        val.update(machine=machine['id'],observed_at=now());rows.append(val)
    result={'schema':'bh/native-nodes-snapshot/v1','origin_sha256':h,'run_id':row['id'],'observed_at':now(),'rows':rows}
    save(rd/'NATIVE-NODES.json',result);return result

def request(row,rd):
    if row.get('return_artifact') or row.get('execution_outcome'):return
    if not regular(P(rd)/'native-process.json'):return
    signature=(row['origin_sha256'],stamp(P(rd)/'NATIVE-CURRENTNESS.json'))
    LANE.request(row['id'],signature,lambda:collect(dict(row),P(rd)),ttl=5)
