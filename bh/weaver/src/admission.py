"""Operator intents control launch; WIP is an advisory projection.

A historical UNKNOWN effect keeps its reconciliation identity. Only a queued
intent with positive never-dispatched evidence is eligible for first launch.
"""
from __future__ import annotations
from .core import *

TERMINAL={'RETURN_READY','RETURN_ARCHIVED','RETURN_RECONCILIATION','RECOVERY_REQUIRED','UNKNOWN','ABORTED','CANCELLED','GATE'}

def never_dispatched(jobs,row):
    rd=jobs.path(row['id'])
    if row.get('started_at') or row.get('effect_started') or row.get('execution_outcome'):return False
    if row.get('state') not in {'QUEUED','RESERVED','LAUNCH_RETRYABLE'}:return False
    for name in ['supervisor.json','native-process.json','DEPLOYMENT.json','dispatch.json']:
        if (rd/name).exists():return False
    return True

def live(jobs,row):
    from .jobs import matches
    return matches(obj(jobs.path(row['id'])/'supervisor.json',{}))

def reserve(jobs,row):
    from . import releases
    rd=jobs.path(row['id']);row=dict(row)
    row.update(state='RESERVED',entry_release=releases.current(),slot_held=False,
               advisory_only=True,execution_slot=False,queue_reason=None)
    save(rd/'run.json',row);journal(rd,'OPERATOR_INTENT_RELEASED',policy='LAUNCH_ON_ENTER',run_id=row['id'])
    jobs.launch(row)
    return jobs.read(row['id'])

def queued(jobs,row):
    from . import intents
    if live(jobs,row):return row
    if not never_dispatched(jobs,row):
        row={**row,'state':'UNKNOWN','reconciliation_pending':True,'slot_held':False,'gate':'QUEUED_EFFECT_RECONCILIATION'}
        save(jobs.path(row['id'])/'run.json',row);return row
    if row.get('queue_reason') in {'MACHINE_ALLOCATION','RESOURCE_LEASE','AUTHORITY_RECEIPT'}:
        return {**row,'admission_reason':'NAMED_RESOURCE_PREDICATE'}
    src=jobs.folder.location(row.get('operator_name') or row['package_name'])
    if not regular(src):src=P(row.get('origin',''))
    if not regular(src) or sha(src)!=row['origin_sha256']:
        return {**row,'admission_reason':'EXACT_ORIGIN_READBACK'}
    meta=package(src)
    intent=intents.prepare(meta,row.get('operator_name') or row['package_name'],jobs.state)
    if intent:return intent
    return reserve(jobs,row)

def existing(jobs,row):
    if row.get('state')=='QUEUED':return queued(jobs,row)
    if row.get('state')=='LAUNCH_RETRYABLE' and never_dispatched(jobs,row):return reserve(jobs,row)
    if row.get('state') in {'RESERVED','RUNNING','ABORTING','FINALIZING'}:
        if live(jobs,row):return row
        row={**row,'state':'UNKNOWN','gate':'SUPERVISOR_RECONCILIATION','slot_held':False,'execution_slot':False,'reconciliation_pending':True}
        save(jobs.path(row['id'])/'run.json',row)
    return row

def promote(jobs):
    results=[]
    with lease(jobs.state/'admission.lock'):
        for row in sorted(jobs.raw_rows(),key=lambda r:r.get('created_at','')):
            try:
                if row.get('state')=='QUEUED':results.append(queued(jobs,row))
                elif row.get('state') in TERMINAL and row.get('slot_held'):
                    value={**row,'slot_held':False,'execution_slot':live(jobs,row),'reconciliation_pending':bool(row.get('reconciliation_pending') or row.get('execution_outcome') in {'UNKNOWN','ABORTED'})}
                    save(jobs.path(row['id'])/'run.json',value);results.append(value)
            except Exception as exc:
                journal(jobs.path(row['id']),'ADMISSION_RECONCILIATION',code=getattr(exc,'code',type(exc).__name__))
    return results

def wip(jobs):
    from .naming import goose_key
    owners={}
    for r in jobs.raw_rows():
        key=goose_key(r.get('owner_goose'));adv=config().get('slots_per_goose','UNBOUNDED')
        v=owners.setdefault(key,{'live':0,'reconciliation':0,'queued':0,'advisory':adv,'admission':'OPERATOR_ENTER'})
        v['live']+=int(live(jobs,r));v['queued']+=int(r.get('state')=='QUEUED')
        v['reconciliation']+=int(bool(r.get('reconciliation_pending') or r.get('state')=='UNKNOWN'))
    return {'schema':'bh/wip-advisory/v1','policy':config().get('wip_policy','ADVISORY_ONLY'),'concurrent_runs':config().get('concurrent_runs','UNBOUNDED'),'owners':owners}

def normalize(jobs,rid,body):
    """Recover convenience fields from the route and exact local package bytes."""
    h=rid.removeprefix('run-')
    if not re.fullmatch('[a-f0-9]{64}',h):raise Boundary('RUN_KEY_IDENTITY')
    notes=[]
    if isinstance(body,list) and len(body)==1 and isinstance(body[0],dict):body=body[0];notes.append('SINGLE_ITEM_REQUEST_NORMALIZED')
    if body is None:body={};notes.append('ROUTE_IDENTITY_USED')
    if not isinstance(body,dict):body={};notes.append('REQUEST_METADATA_NORMALIZED')
    given=body.get('sha256') or body.get('origin_sha256')
    if given is not None and given!=h:raise Boundary('RUN_KEY_IDENTITY')
    name=body.get('name') or body.get('package_name')
    if isinstance(name,str):
        p=jobs.folder.location(name)
        if regular(p) and sha(p)==h:return name,h,notes
    prior=jobs.read(rid)
    if prior and isinstance(prior.get('operator_name'),str):return prior['operator_name'],h,notes+['EXACT_RUN_NAME_REUSED']
    matches=[]
    for p in jobs.folder.root('loom-weave').glob('*.zip'):
        if regular(p) and not p.name.startswith('ret-') and sha(p)==h:matches.append(p.name)
    if matches:return sorted(matches)[0],h,notes+['EXACT_FOLDER_IDENTITY_RESOLVED']
    raise Boundary('PACKAGE_IDENTITY_READBACK',{'run_id':rid,'disposition':'KEEP_OPERATOR_INTENT'})
