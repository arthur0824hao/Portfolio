#!/usr/bin/env python3
"""Checkbook: 0 identical, 1 different, no number if unreadable. Never a seat receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys


def snapshot(work):
    h = work / 'Obsidian/BH/Harness'
    pointer = (h/'current.json').read_bytes()
    rev = json.loads(pointer)['revision']
    if not re.fullmatch('[0-9a-f]{64}', rev) or json.loads((h/'ACTIVE.json').read_bytes())['revision'] != rev:
        raise ValueError('invalid selection')
    selected = h/'revisions'/rev
    if selected.resolve() != h.resolve()/'revisions'/rev:
        raise ValueError('unexpected revision path')
    by_name = {}
    def add(key, p):
        if p.is_symlink() or not p.resolve(strict=True).is_relative_to(h.resolve()) or not p.is_file():
            raise ValueError('bad input '+key)
        by_name[key] = hashlib.sha256(p.read_bytes()).hexdigest()
    add('CONTENT-MANIFEST.json', selected/'CONTENT-MANIFEST.json')
    manifest = json.loads((selected/'CONTENT-MANIFEST.json').read_bytes())
    if manifest['revision'] != rev:
        raise ValueError('manifest selection')
    for key, row in manifest['files'].items():
        add('selected/'+key, selected/key)
        if by_name['selected/'+key] != row['sha256']:
            raise ValueError('mismatched selected source '+key)
    for key in ('L0/INSTRUCTIONS-MANIFEST.json','L0/G-GLOBAL.md','L0/G-PROJECT.md',
                'L0/H-GLOBAL.md','L0/H-PROJECT.md','L1/RETURN-STRUCTURE.md',
                'L0/PROMPT-TEMPLATE.md','L0/PROMPT-TEMPLATE.md.compose.json','L1/WORKTIME/DEFAULT.json'):
        add(key,h/key)
    def failed(e):
        raise e
    for base in ('L1/WORKTIME','L0/PROMPT','L0/INJECTION','L0/sk-router'):
        for directory, dirs, files in os.walk(h/base, onerror=failed):
            folder = Path(directory)
            dirs[:] = [s for s in dirs if s not in ('__pycache__','.pytest_cache')]
            if any((folder/s).is_symlink() for s in dirs):
                raise ValueError('redirected folder')
            for name in files:
                if name.endswith(('.pyc','.pyo')) or (name.startswith('.syncthing.') and name.endswith('.tmp')):
                    continue
                p = folder/name
                add(str(p.relative_to(h)),p)
    if pointer != (h/'current.json').read_bytes():
        raise ValueError('selection changed')
    return dict(revision=rev,files=by_name)


def compare(a,b):
    return sorted(k for k in a['files'].keys() | b['files'].keys()
                  if a['files'].get(k)!=b['files'].get(k))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--local', action='store_true')
    ap.add_argument('--report', action='store_true')
    args=ap.parse_args()
    w=Path(os.environ.get('WORK_ROOT') or Path.home()/'Work')
    pointer=w/'.bh/Thread/.cluster/PRIMARY.json'
    before=pointer.read_bytes()
    info=json.loads(before)
    primary=info['primary']
    me=socket.gethostname().split('.')[0].lower()
    local=snapshot(w)
    if args.local:
        print(json.dumps(dict(host=me,primary=primary,term=info['term'],**local)))
        return
    other=local
    if primary != me:
        if primary not in ('node-c','node-a'):
            raise ValueError('no automatic check to emergency hosts')
        remote=shlex.quote(info['members'][primary]['work_root'])
        cmd=f'cd {remote} && WORK_ROOT=$PWD python3 -B .bh/scripts/po/harness-aligned.py --local'
        res=subprocess.run(['ssh','-nT','-oBatchMode=yes','-oConnectTimeout=7',primary,cmd],
                           capture_output=True,timeout=20,check=True)
        other=json.loads(res.stdout)
        if (other['host'],other['primary'],other['term']) != (primary,primary,info['term']):
            raise ValueError('unexpected peer')
    if before!=pointer.read_bytes():
        raise ValueError('primary changed')
    diff=compare(local,other)
    value=int(bool(diff) or local['revision']!=other['revision'])
    if args.report:
        print(json.dumps(dict(local=me,primary=primary,selection=local['revision'],
                              peer_selection=other['revision'],files=len(local['files']),
                              compared=me!=primary,differences=diff,value=value)))
    else:
        print(value)


if __name__=='__main__':
    try:
        main()
    except (KeyError,OSError,TypeError,AttributeError,ValueError,subprocess.SubprocessError) as exc:
        print('harness-aligned: '+str(exc)[:240],file=sys.stderr)
        sys.exit(2)
