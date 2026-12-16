#!/usr/bin/env python3
"""Local observations only. No peer probes, repairs, network, publication or scheduler."""
import hashlib, argparse, json, os, re, socket, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from harness_routes import routes

def snapshot(work):
    from harness_receive import member, verify_selection
    h=(work/'Obsidian/BH/Harness').resolve(strict=True)
    def selectors():
        return (member(h,'current.json').read_bytes(), member(h,'ACTIVE.json').read_bytes(),
                os.readlink(h/'current'), member(h,'.mirror.json').read_bytes())
    initial=selectors()
    cur,active=map(json.loads,initial[:2])
    if any(cur[k]!=active[k] for k in ("request_id","revision","parents")):
        raise ValueError('pointer split')
    rev=cur['revision']
    if (not re.fullmatch('[0-9a-f]{64}',rev) or json.loads(initial[1])['revision']!=rev
            or initial[2]!='revisions/'+rev):
        raise ValueError('selector mismatch')
    base=h/'revisions'/rev
    if base.resolve(strict=True)!=base:
        raise ValueError('revision link')
    files=verify_selection(base,rev)
    man=json.loads(files['CONTENT-MANIFEST.json'])
    meta=json.loads(files['REVISION.json'])
    if man['revision']!=rev or meta['revision']!=rev or meta['parents']!=man['parents']:
        raise ValueError("invalid revision metadata")
    manifest=man['files']
    if {k:v['sha256'] for k,v in manifest.items()}!={k:hashlib.sha256(v).hexdigest() for k,v in files.items() if k not in ('CONTENT-MANIFEST.json','REVISION.json')}:
        raise ValueError('manifest disagreement')
    pin=json.loads(initial[3])
    if pin['revision']!=rev or pin['files']!={k:v['sha256'] for k,v in manifest.items()}:
        raise ValueError('mirror pin mismatch')
    changed=sum(member(h,k).read_bytes()!=files[k] for k in manifest)
    if selectors()!=initial:
        raise ValueError('selection changed')
    return rev,changed

def observe(work):
    node=socket.gethostname().split('.')[0]
    root=work/'.bh/Thread/.cluster/PRIMARY.json'
    if not work.is_absolute() or str(work).startswith("/share/nas") or ".." in work.parts:
        raise ValueError("unsafe work root")
    rows=routes(work)
    here=rows[node]
    if not here['background'] or str(work)!=here['root']:
        raise ValueError('disabled or mismatched local root')
    raw=root.read_bytes()
    primary=json.loads(raw)['primary']
    if primary not in rows:
        raise ValueError('unknown primary')
    role='primary' if primary==node else 'replica'
    rev,changed=snapshot(work)
    if root.read_bytes()!=raw or routes(work)!=rows:
        raise ValueError('role or routes changed')
    peers={}
    for host,row in rows.items():
        if host==node:continue
        eligible=(role=='primary' and row['receive'] and row['background'])
        peers[host]=dict(eligible=eligible,observed=False,
                         skipped='LOCAL_ONLY' if eligible else 'NOT_ELIGIBLE')
    return dict(node=node,primary=primary,role=role,rev=rev[:12],local_ok=True,
                eligible_receiver=role=='replica' and here['receive'],
                tracked_differences=changed,peers=peers,delivery='UNVERIFIED',
                state='LOCAL_DRIFT' if changed else 'LOCAL_VERIFIED',
                follow_up='review tracked edits with harness-mirror --check' if changed else 'none')

def main():
    parser=argparse.ArgumentParser()
    for flag in ('--force','--dry-run','--local-only'):
        parser.add_argument(flag,action='store_true')
    parser.parse_args()
    try:
        report=observe(Path(os.environ.get('WORK_ROOT') or Path.home()/'Work'))
    except Exception as error:
        report=dict(state='UNKNOWN',local_ok=False,delivery='UNVERIFIED',reason=type(error).__name__,
                    follow_up='check local configuration and selectors before mirror reconciliation')
    print('HARNESS_GUARD',json.dumps(report,sort_keys=True))
    return 0 if report['state']=='LOCAL_VERIFIED' else 1

if __name__=='__main__':
    sys.exit(main())
