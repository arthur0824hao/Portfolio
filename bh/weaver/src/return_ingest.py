"""PO-owned receipt review and target-scoped inbox staging; actor execution is human transfer."""
from __future__ import annotations
import io, json, zipfile
from .core import *
from . import inbox_pg, naming

def source_receipts(root):
    from .jobs import verify_return
    root=P(root);spec=obj(root/'evidence/INGRESS.json');results=[]
    for item in spec['returns']:
        path=root/clean_rel(item['path'])
        raw,_=stable_read(path,16*1024*1024)
        if digest(raw)!=item['sha256']:raise Boundary('INGRESS_RETURN_DIGEST',item['id'])
        m=verify_return(path,item['origin'],item['origin_sha256'])
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            chapter=next(n.rsplit('/',1)[0] for n in z.namelist() if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json'))
            outcome=json.loads(z.read(chapter+'/pm-result.json'))
            run=json.loads(z.read(chapter+'/return-evidence/resident/run.json'))
            cleanup=json.loads(z.read(chapter+'/return-evidence/HERDR-CLEANUP.json'))
        if run['origin_sha256']!=item['origin_sha256']:raise Boundary('INGRESS_RUN_BINDING',item['id'])
        results.append({'id':item['id'],'return_sha256':item['sha256'],'origin_sha256':item['origin_sha256'],
          'outcome':outcome,'coverage':m.get('coverage'),'cleanup':cleanup,
          'entry_version':run.get('entry_release',{}).get('version'),
          'effect_id':run['effect_id'],'effect_policy':'EXACT_RECEIPT_RECONCILIATION',
          'consumer':item['consumer'],'acceptance':'RETURN_INTEGRITY_SEPARATE_FROM_PRODUCT_OUTCOME'})
    return {'schema':'bh/po-ingress-review/v1','state':'PASS','returns':results,'new_effect_dispatches':0}

def _processed(inbox,thread,target,request,content_sha):
    seen=0
    for history in [thread/'history',inbox/'history']:
        if not history.is_dir() or history.is_symlink():continue
        for base,dirs,files in os.walk(history,followlinks=False):
            dirs[:]=sorted(d for d in dirs if not (P(base)/d).is_symlink())
            for name in sorted(files):
                p=P(base)/name
                if p.suffix.lower()!='.zip' or not regular(p):continue
                seen+=1
                if seen>10000:raise Boundary('INBOX_HISTORY_COVERAGE_BUDGET')
                try:raw,_=stable_read(p,inbox_pg.MAX_ITEM)
                except (Boundary,OSError):continue
                if digest(raw)==content_sha:return {'basis':'HISTORY_EXACT_CONTENT','path':str(p)}
                try:md=inbox_pg.metadata(raw)
                except (Boundary,ValueError,zipfile.BadZipFile):continue
                if md.get('direction')=='return' and md.get('sender')==target and md.get('request_id')==request:
                    return {'basis':'HISTORY_OWN_RECIPIENT_RETURN','path':str(p)}
    return None

def stage_outbox(root,vault):
    root=P(root);spec=obj(root/'OUTBOX.json');inbox,thread=inbox_pg.roots(vault);rows=[]
    if not inbox.is_dir():raise Boundary('INBOX_SOURCE_BINDING')
    with lease(inbox/'.po-stage.lock',blocking=False):
        for item in spec['items']:
            target=naming.known(item.get('target'))
            if target is None:raise Boundary('OUTBOX_CANONICAL_TARGET')
            raw,_=stable_read(root/clean_rel(item['path']),inbox_pg.MAX_ITEM);h=digest(raw)
            if h!=item['sha256']:raise Boundary('OUTBOX_DIGEST')
            md=inbox_pg.metadata(raw);inbox_pg.inspect_payload(raw)
            if md.get('target')!=target or md.get('request_id')!=item['request_id']:raise Boundary('OUTBOX_TARGET_BINDING')
            mid=digest(encoded({'target':target,'request_id':item['request_id'],'sha256':h}))
            processed=_processed(inbox,thread,target,item['request_id'],h)
            if processed:
                rows.append({'state':'ALREADY_CONSUMED','target':target,'message_id':mid,'sha256':h,'history':processed});continue
            folder=inbox/target
            if folder.is_symlink():raise Boundary('OUTBOX_TARGET_SCOPE')
            folder.mkdir(parents=True,exist_ok=True)
            path=folder/identifier(P(item['path']).name)
            if path.exists():
                if not regular(path) or sha(path)!=h:raise Boundary('OUTBOX_PREIMAGE_RECONCILIATION')
                disposition='REUSED'
            else:atomic(path,raw);disposition='STAGED'
            if sha(path)!=h:raise Boundary('OUTBOX_POSITIVE_READBACK')
            receipt={'schema':'bh/inbox-staging/v1','state':'PASS','disposition':disposition,'target':target,
                'message_id':mid,'request_id':item['request_id'],'sha256':h,'path':str(path),
                'dispatch':'CONTEXT_ONLY_NEXT_TARGET_RETURN','consumer_adoption':'ARTHUR_BUS_AND_OWN_CONSUMPTION_RECEIPT'}
            rp=inbox/'.receipts'/(mid+'.json')
            if not rp.exists():save(rp,receipt)
            rows.append(receipt)
    return {'schema':'bh/po-outbox-staging/v1','state':'PASS','items':rows,'actor_dispatches':0}

def target_readback(root,vault):
    from .pg import PG
    from .harness_context import resolve
    root=P(root);staged=obj(root/'results/node-results/inbox-stage.json')
    _,m,_=resolve(vault);rows=[]
    with PG() as db:
        for item in staged.get('items',[]):
            if item['state']=='ALREADY_CONSUMED':rows.append(item);continue
            found=db.query('SELECT message_id,target_key,content_sha256,blob_rel,state,request_id FROM bh_weaver.inbox_item WHERE message_id=$1 AND target_key=$2',[item['message_id'],item['target']])
            if len(found)!=1:raise Boundary('TARGET_INBOX_INDEX_READBACK',item['message_id'])
            record=found[0];path=P(vault)/'Harness/Inbox'/clean_rel(record['blob_rel'])
            if record['content_sha256']!=item['sha256'] or sha(path)!=item['sha256']:raise Boundary('TARGET_INBOX_BLOB_READBACK')
            rows.append({'message_id':record['message_id'],'target':record['target_key'],'state':record['state'],'request_id':record['request_id'],'blob_sha256':record['content_sha256']})
    return {'schema':'bh/target-inbox-readback/v1','state':'PASS','harness_revision':m['revision_id'],'items':rows,
      'next_target_return':'ARMED','inspection_effect':'READ_ONLY','actual_recipient_consumption':'OWN_RECEIPT'}
