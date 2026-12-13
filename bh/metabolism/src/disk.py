"""Bounded volume sensors. No walks or network lookups. Personal counts come from named receipts."""
from __future__ import annotations
import os, sys, time, json, socket, argparse
from pathlib import Path
from datetime import datetime, timezone

def local(path, mounts):
    # Inspect the kernel's existing mount table BEFORE touching a target or resolving a link.
    fields = [r.split() for r in mounts.splitlines() if ' - ' in r]
    entries = {Path(r[4].replace('\\040', ' ')): r[r.index('-')+1] for r in fields}
    if not path.is_absolute() or '..' in path.parts: return False
    for p in reversed([path,*path.parents]):
        if p in entries and entries[p] not in ('ext4','xfs','btrfs'):return False
    if Path('/') not in entries:return False
    # Never issue an lstat on a child before rejecting a symlink or nonlocal mount above it.
    import stat
    for p in reversed([path,*path.parents]):
        try:
            if not stat.S_ISDIR(p.lstat().st_mode):return False
        except FileNotFoundError:
            return True
        except OSError:
            return False
    return True

def volume(s):
    size = s.f_frsize
    used = (s.f_blocks - s.f_bfree) * size
    avail = s.f_bavail * size
    tot = s.f_blocks * size
    return {'total_bytes':tot, 'used_bytes':used,'available_bytes':avail,
            'reserved_bytes':(s.f_bfree-s.f_bavail)*size,
            'total_gb':round(tot/2**30,1),'free_gb':round(avail/2**30,1),
            'used_pct':round(100*used/(used+avail),2) if used+avail else None,
            'device_pct':round(100*used/tot,2) if tot else None}

def sample(machine, mounts, statvfs=os.statvfs):
    name=machine.lower().split('.')[0]
    roots={'node-a':('node-a.wsl',Path('~/Work')),
           'node-c':('node-c',Path('<WORK_ROOT>')),
           'node-x':('node-x',Path('/var/tmp')),
           'node-b':('node-b',Path('/var/tmp'))}
    node,p=roots[name]
    if not local(p,mounts):raise ValueError('nonlocal-or-unknown-mount')
    return {'schema':'bh/node-volume/v1','host':node,'at':datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'producer':'po/disk.py','reader':'disk-md.py','retention':'latest','nas_access':'none',
            'fs':{str(p):volume(statvfs(p))},'dirs':{},'quick':True,
            'personal_usage':None,'scope':'local-volume-only','expires_after_sec':86400}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--quick',action='store_true',help='backwards compatible; quick is always used')
    ap.add_argument('--publish',action='store_true')
    ap.add_argument('host',nargs='?')
    args=ap.parse_args()
    name=socket.gethostname().lower().split('.')[0]
    if args.host and args.host not in (name, 'node-a.wsl' if name=='node-a' else name):
        ap.error('host argument does not identify the local node')
    mt=Path('/proc/self/mountinfo').read_text()
    r=sample(name,mt)
    data=json.dumps(r,ensure_ascii=False)
    if args.publish or args.quick:
        p=Path(next(iter(r['fs'])))
        if name in ('node-b','node-x'):p=p/'arthur0824hao'
        d=p/'.bh/runtime/node-volume'
        if not local(d,mt) or p.stat().st_uid!=os.getuid():raise ValueError('not local or wrong owner')
        os.umask(0o077)
        d.mkdir(exist_ok=True,parents=True)
        if d.stat().st_uid!=os.getuid() or d.stat().st_mode&0o022:raise ValueError('unsafe output')
        t=d/('current.'+str(os.getpid()))
        with t.open('x') as f:f.write(data+'\n')
        t.replace(d/'current.json')
    print(data)
if __name__=='__main__':main()
