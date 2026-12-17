"""Acceptance is receipt-derived. Elapsed time and terminal coverage are separate."""
from __future__ import annotations
import io, math, datetime, zipfile
from .core import *
TERMINAL={'PASS','GATE','UNKNOWN','ABORTED','CANCELLED','SUPERSEDED'}

def compute(playbook, receipts, *, run_id, origin_sha256, source, observed_at=None, fresh=True, live=None):
    scenes=[];weights=[];accepted=[];terminal=0;items=[];valid=True
    for scene in playbook.get('scenes',[]):
        beats=scene.get('beats',[])
        if not beats:valid=False
        scene_total=0.0;scene_accepted=0.0;scene_terminal=0
        for beat in beats:
            weight=beat.get('weight',1)
            if isinstance(weight,bool) or not isinstance(weight,(int,float)) or not math.isfinite(weight) or weight<0:valid=False;weight=0
            binding=beat.get('resident_binding') or beat.get('binding',{});kind=binding.get('type');ref=binding.get('ref')
            # Human/LLM acceptance stays with its own receipt producer.
            result=receipts.get(ref,{}) if kind=='machine' else receipts.get('controller',{}) if kind=='controller' else receipts.get('receipt:'+str(ref),{}) if kind=='receipt' else receipts.get('beat:'+str(beat.get('id')),{})
            state=result.get('state','PENDING') if isinstance(result,dict) else 'PENDING'
            passed=state=='PASS';done=state in TERMINAL
            weights.append(weight);accepted.append(weight if passed else 0);scene_total+=weight;scene_accepted+=weight if passed else 0;terminal+=int(done);scene_terminal+=int(done)
            items.append({'id':beat.get('id'),'scene':scene.get('id'),'binding':binding,'weight':weight,'state':state,'gate':result.get('gate') if isinstance(result,dict) else None})
        scenes.append({'id':scene.get('id'),'title':scene.get('title'),'accepted_weight':scene_accepted,'total_weight':scene_total,'terminal':scene_terminal,'total_beats':len(beats)})
    total=sum(weights);done=sum(accepted);determinate=valid and bool(weights) and total>0
    fraction=done/total if determinate and fresh else None
    return {'schema':'bh/resident-progress/v1','run_id':run_id,'origin_sha256':origin_sha256,'basis':'DURABLE_PLAYBOOK_ACCEPTANCE_WEIGHT','fraction':fraction,'last_fraction':done/total if determinate else None,'accepted_weight':done,'total_weight':total if determinate else None,'accepted_beats':sum(i['state']=='PASS' for i in items),'terminal_count':terminal,'total_beats':len(items),'live':live,'freshness':'FRESH' if fresh else 'STALE','source':source,'observed_at':observed_at,'scenes':scenes,'beats':items,'coverage':'DEFINED' if determinate else 'DENOMINATOR_READBACK'}

def view(row,rd,folder):
    rid=row['id'];h=row['origin_sha256'];rd=P(rd);playbook={};receipts={};basis='EMPTY';fresh=True;at=None
    root_candidates=[]
    capsule=rd/'capsule'
    if capsule.is_dir():root_candidates=[p for p in capsule.iterdir() if p.is_dir() and not p.is_symlink()]
    for root in root_candidates:
        pb=obj(root/'PLAYBOOK.json',{})
        if pb:playbook=pb
        for p in (root/'results/receipts').glob('*.json'):
            r=obj(p,{})
            if r.get('origin_sha256')==h:receipts['receipt:'+p.stem]=r;basis='EXACT_ORIGIN_STEP_RECEIPTS'
        for directory in [root/'returns',root/'native-return/returns']:
            for p in directory.glob('*.return.json'):
                value=obj(p,{})
                if value.get('origin_sha256') not in (None,h):continue
                name=p.name.removesuffix('.fabric.return.json') if p.name.endswith('.fabric.return.json') else 'controller' if p.name=='controller.return.json' else None
                if name:receipts[name]=value;basis='EXACT_RUN_DIRECTORY'
    snap=obj(rd/'NATIVE-PROGRESS.json',{})
    if snap.get('origin_sha256')==h and snap.get('run_id')==rid:
        probe=snap.get('probe',{});at=snap.get('observed_at')
        try:age=max(0,(datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(at)).total_seconds());fresh=age<=20
        except (TypeError,ValueError):fresh=False
        if isinstance(probe.get('returns'),dict):receipts.update(probe['returns']);basis='RUN_PINNED_NATIVE_OBSERVATION'
        if isinstance(snap.get('playbook'),dict):playbook=snap['playbook']
    if not playbook:
        origin=P(row.get('origin') or '/__absent__')
        if regular(origin):
            try:
                meta=package(origin)
                if meta['sha256']==h:
                    with zipfile.ZipFile(io.BytesIO(meta['raw'])) as z:playbook=json.loads(z.read(meta['chapter']+'/PLAYBOOK.json'))
            except (Boundary,ValueError,KeyError,zipfile.BadZipFile):pass
    if not snap and regular(rd/'native.log') and regular(rd/'NATIVE-CURRENTNESS.json'):
        try:
            native_origin=rd/'native-input'/row['package_name']
            meta=package(native_origin)
            if meta['sha256']!=h:raise Boundary('PROGRESS_LEGACY_ORIGIN')
            w=meta['weave'];expected=w['tracker']+'-'+w['fingerprint']+'-'+h[:12]
            log=rd/'native.log'
            with log.open('rb') as f:f.seek(max(0,log.stat().st_size-262144));tail=f.read()
            for line in reversed(tail.decode('utf-8','replace').splitlines()):
                if not line.startswith('WEAVER_PROGRESS '):continue
                value=json.loads(line[len('WEAVER_PROGRESS '):])
                if value.get('run_key')!=expected:continue
                machine_states=value.get('machines',{})
                if not isinstance(machine_states,dict):break
                for mid,state in machine_states.items():
                    if mid in {m['id'] for m in w.get('machines',[])}:
                        receipts[mid]={'state':state.get('state','PENDING')} if isinstance(state,dict) else {'state':state}
                receipts['controller']={'state':value.get('controller','PENDING')}
                age=max(0,time.time()-log.stat().st_mtime);contact=value.get('contact_age_s')
                fresh=isinstance(contact,(int,float)) and contact+age<=65
                at=datetime.datetime.fromtimestamp(log.stat().st_mtime,datetime.timezone.utc).isoformat();basis='EXACT_RUN_NATIVE_WEAVER_PROGRESS'
                break
        except (Boundary,OSError,ValueError,KeyError):pass
    if row.get('return_artifact'):
        try:
            from .lifecycle import surface_projection
            observation=surface_projection(row,folder)
            if observation['state'] in {'RETURN_READY','RETURN_ARCHIVED'}:
                art=observation['return_artifact'];raw,_=stable_read(art['path'],512*1024*1024)
                if digest(raw)!=art['sha256']:raise Boundary('PROGRESS_RETURN_DIGEST')
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    chapter=next(n.split('/')[0] for n in z.namelist() if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json'))
                    if chapter+'/PLAYBOOK.json' in z.namelist():playbook=json.loads(z.read(chapter+'/PLAYBOOK.json'))
                    for n in z.namelist():
                        if n.startswith(chapter+'/results/receipts/') and n.endswith('.json'):
                            item=json.loads(z.read(n))
                            if item.get('origin_sha256')==h:receipts['receipt:'+P(n).stem]=item
                        if n.startswith(chapter+'/returns/') or n.startswith(chapter+'/native-return/returns/'):
                            name=P(n).name
                            if name.endswith('.fabric.return.json'):ref=name.removesuffix('.fabric.return.json')
                            elif name=='controller.return.json':ref='controller'
                            else:continue
                            r=json.loads(z.read(n))
                            if r.get('origin_sha256') in (None,h):receipts[ref]=r
                    basis='VERIFIED_RETURN_MANIFEST';fresh=True;at=observation['return_observation']['observed_at']
            else:fresh=False;basis='RETURN_RECONCILIATION'
        except (Boundary,OSError,ValueError,KeyError,zipfile.BadZipFile):fresh=False;basis='RETURN_RECONCILIATION'
    from .jobs import matches
    identity=obj(rd/'native-process.json',{}) or obj(rd/'supervisor.json',{})
    live=int(matches(identity)) if identity else None
    result=compute(playbook,receipts,run_id=rid,origin_sha256=h,source=basis,observed_at=at,fresh=fresh,live=live)
    result['execution_state']=row.get('execution_state',row.get('state'));result['gate']=row.get('gate')
    # BH_DAG_A_PERCENT_FROM_PLAYBOOK_OR_CONTEXT_V1 — weave DAG is fabric→scene→beat;
    # playbook beats are the machine acceptance denominator when LOOM nodes are absent.
    if result.get('fraction') is None and isinstance(result.get('last_fraction'),(int,float)):
        result['fraction']=result['last_fraction']
    if result.get('accepted_nodes') is None and isinstance(result.get('accepted_beats'),int):
        result['accepted_nodes']=result['accepted_beats']
    if result.get('total_nodes') is None and isinstance(result.get('total_beats'),int):
        result['total_nodes']=result['total_beats']
    # Prefer sealed RETURN-CONTEXT node_progress when present (authoritative machine finale rollup).
    try:
        art=row.get('return_artifact') or {}
        path=P(art.get('path') or '/__absent__')
        if regular(path):
            with zipfile.ZipFile(path) as z:
                ctx_name=next((n for n in z.namelist() if n.endswith('/RETURN-CONTEXT.json') and n.count('/')==1),None)
                if ctx_name:
                    ctx=json.loads(z.read(ctx_name));np=ctx.get('node_progress') or {}
                    acc=np.get('accepted_nodes');tot=np.get('total_nodes')
                    if isinstance(acc,int) and isinstance(tot,int) and tot>0:
                        result.update(accepted_nodes=acc,total_nodes=tot,fraction=acc/tot,last_fraction=acc/tot,
                                      terminal_count=np.get('terminal_count',result.get('terminal_count')),
                                      nodes=np.get('nodes',result.get('nodes')),
                                      source='RETURN_CONTEXT_NODE_PROGRESS',freshness='IMMUTABLE_VERIFIED_RETURN')
    except (OSError,ValueError,KeyError,zipfile.BadZipFile):pass
    return result

def bar(p,width=12):
    """Acceptance bar from weave DAG counts (fabric→scene→beat / playbook beats / loom nodes)."""
    p=dict(p or {})
    fraction=p.get('fraction')
    stale=p.get('freshness')=='STALE'
    if not isinstance(fraction,(int,float)) or not math.isfinite(fraction):
        # Prefer last known DAG fraction, then explicit node/beat rollups.
        for key in ('last_fraction','display_fraction'):
            v=p.get(key)
            if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v):
                fraction=v;break
        else:
            acc=p.get('accepted_nodes',p.get('accepted_beats'))
            tot=p.get('total_nodes',p.get('total_beats'))
            if isinstance(acc,int) and not isinstance(acc,bool) and isinstance(tot,int) and not isinstance(tot,bool) and tot>0:
                fraction=acc/tot
    if stale and isinstance(p.get('last_fraction'),(int,float)) and not isinstance(p.get('last_fraction'),bool):
        # Keep stale marker but still show determinate last fraction when live fraction absent.
        if not isinstance(fraction,(int,float)) or not math.isfinite(fraction):
            fraction=p['last_fraction']
    if p.get('basis')=='DURABLE_LOOM_NODE_ACCEPTANCE' and p.get('node_evidence_coverage')==0:
        # Coarse playbook/beat lane may still be determinate while node evidence is catching up.
        coarse=p.get('coarse_progress') or {}
        cf=coarse.get('fraction',coarse.get('last_fraction'))
        if isinstance(cf,(int,float)) and math.isfinite(cf):
            value=max(0,min(1,cf));cells=int(value*width)
            return '['+'█'*cells+'·'*(width-cells)+'] ~'+str(int(value*100))+'%'
        return '['+'·'*width+'] 取證'
    if not isinstance(fraction,(int,float)) or not math.isfinite(fraction):return '['+'·'*width+'] --'
    value=max(0,min(1,fraction));cells=int(value*width)
    return '['+'█'*cells+'·'*(width-cells)+'] '+('~' if stale else '')+str(int(value*100))+'%'

# PM integration owns the projection; native writers retain receipt authority.
_legacy_view=view
def view(row,rd,folder):
    from .progress_compat import view as node_view
    return node_view(row,rd,folder,_legacy_view)

# BH_FIXED_ABI_PROGRESS_V1
_ABI_PREVIOUS_VIEW=view
def view(row,rd,folder):
    import json,pathlib
    p=pathlib.Path(rd)/'ABI-PROGRESS.json'
    if not p.is_file():return _ABI_PREVIOUS_VIEW(row,rd,folder)
    value=json.loads(p.read_text());accepted=value.get('accepted_nodes',0)
    total=value.get('total_nodes') or value.get('total_declared_nodes') or len(value.get('nodes') or [])
    value['total_nodes']=total
    return {**value,'fraction':accepted/total if total else None,'total_beats':total,'accepted_beats':accepted,'coverage':'FIXED_ABI_DURABLE_NODE_RECEIPTS','live_nodes':value.get('live',0)}

