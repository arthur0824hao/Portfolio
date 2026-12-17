"""Verified return -> exact origin custody -> terminal publication.

Filesystem operations execute in Weaver's bounded publication helper. Every
source release requires an immutable destination and a preimage readback.
"""
from __future__ import annotations
import contextlib, errno, hashlib, io, json, os, pathlib, stat, time, zipfile
from .core import Boundary, atomic, clean_rel, digest, encoded, identifier, lease, now, obj, regular, save, sha, stable_read, state_home, sync_dir
P=pathlib.Path
from collections import OrderedDict
import threading
_VERIFY_CACHE=OrderedDict()
_VERIFY_LOCK=threading.Lock()
FEATURE='SUBPO_ORIGIN_RETURN_TRANSACTION_V3'
ACCEPT={'ARCHIVED','ORIGIN_ALREADY_EXTERNAL'}


def manifest_bytes(raw, row):
    from .jobs import verify_return
    m=verify_return(io.BytesIO(raw),row['package_name'],row['origin_sha256'])
    if m.get('return') != 'ret-'+row['package_name']:
        raise Boundary('RETURN_NAME_IDENTITY')
    return m


def verified(path,row,expected=None):
    path=P(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):raise Boundary('RETURN_REGULAR_CUSTODY')
    st=path.lstat();key=(str(path),st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size,row['package_name'],row['origin_sha256'],expected)
    with _VERIFY_LOCK:
        if key in _VERIFY_CACHE:
            a,m=_VERIFY_CACHE[key];_VERIFY_CACHE.move_to_end(key);return dict(a),dict(m)
    raw,ident=stable_read(path,512*1024*1024);h=digest(raw)
    if expected and h!=expected:raise Boundary('RETURN_ARTIFACT_DIGEST')
    m=manifest_bytes(raw,row)
    a={'path':str(path),'sha256':h,'state':'VERIFIED','file_identity':list(ident),'coverage':m.get('coverage')}
    with _VERIFY_LOCK:
        _VERIFY_CACHE[key]=(dict(a),dict(m))
        while len(_VERIFY_CACHE)>256:_VERIFY_CACHE.popitem(last=False)
    return a,m


def _identity(p):
    s=P(p).lstat();return [s.st_dev,s.st_ino,s.st_mtime_ns,s.st_size]


def _safe(p):
    p=P(p)
    if p.is_symlink() or any(x.is_symlink() for x in p.parents):raise Boundary('CUSTODY_PATH_REGULARITY',str(p))
    return p


def publish_exact(path,raw):
    """Single writer publishes staged bytes and reopens the final name."""
    path=_safe(path);h=digest(raw)
    if path.exists():
        if regular(path) and sha(path)==h:return 'EXISTING_VERIFIED'
        raise Boundary('DESTINATION_IDENTITY_RECONCILIATION',str(path))
    atomic(path,raw)
    if sha(path)!=h:raise Boundary('DESTINATION_POSTIMAGE')
    sync_dir(path.parent);return 'PUBLISHED_VERIFIED'


def _active_other(folder,row,h):
    for p in (folder.state/'runs').glob('*/run.json'):
        v=obj(p,{}) or {}
        if v.get('id')!=row['id'] and v.get('origin_sha256')==h and (v.get('effect_started') or v.get('state') in {'QUEUED','RESERVED','RUNNING','DISPATCHING','ABORTING','FINALIZING'}):
            return {'run_id':v.get('id'),'state':v.get('state')}
    return None


def _archive(source,target,raw,identity,journal,kind):
    """PREPARED -> destination readback -> source identity -> release -> receipt."""
    source=_safe(source);target=_safe(target);h=digest(raw)
    record={'schema':'bh/origin-custody-step/v3','state':'PREPARED','source':str(source),'target':str(target),'sha256':h,'source_identity':identity,'kind':kind}
    save(journal,record)
    # Publication and source release use the common root/folder mutation locks.
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.exists():publish_exact(target,raw)
    if not regular(target) or sha(target)!=h:raise Boundary('ARCHIVE_POSTIMAGE')
    save(journal,{**record,'state':'DESTINATION_VERIFIED'})
    if source.exists():
        if _identity(source)!=identity or sha(source)!=h:raise Boundary('SOURCE_IDENTITY_RECONCILIATION')
        source.unlink();sync_dir(source.parent)
    result={**record,'state':'ARCHIVED','at':now()};save(journal,result);return result


def _history_origin(folder,row,ret):
    """Recover original bytes from existing exact custody, including the sealed ret."""
    h=row['origin_sha256'];name=row['package_name'];history=folder.root('history')
    candidates=[]
    if row.get('origin'):candidates.append(P(row['origin']))
    candidates.extend([history/name,history/'origins'/h/name])
    for p in candidates:
        if regular(p) and not p.is_symlink():
            try:
                raw,_=stable_read(p)
                if digest(raw)==h:return raw,{'source':str(p),'sha256':h}
            except (Boundary,OSError):pass
    from .origin_custody import read_origin
    try:
        return read_origin(history,h,name,limit=2*1024**3,allow_hot=False)
    except FileNotFoundError:
        pass
    # Without indexed monthly custody, recover the exact embedded origin.
    with zipfile.ZipFile(ret) as z:
        hits=[n for n in z.namelist() if n.endswith('/ORIGIN/'+name)]
        for n in hits:
            raw=z.read(n)
            if digest(raw)==h:return raw,{'source':str(ret)+'!/'+n,'sha256':h}
    # BH_HISTORY_ORIGIN_NAME_FIRST_V1 — do not digest the entire history tree on publish.
    scanned=0
    named=[]
    named.extend(sorted((history/'origins'/h).glob('*.zip')) if (history/'origins'/h).is_dir() else [])
    named.extend(sorted(history.glob(P(name).stem+'*.zip'))[:32])
    seen=set()
    for p in named:
        try:rp=str(p.resolve())
        except OSError:rp=str(p)
        if rp in seen:continue
        seen.add(rp)
        scanned+=1
        if p.name.startswith('ret-') or not regular(p) or p.is_symlink():continue
        try:
            raw,_=stable_read(p)
            if digest(raw)==h:return raw,{'source':str(p),'sha256':h}
        except (Boundary,OSError):continue
    return None,{'state':'ORIGIN_EXTERNAL_OBSERVATION','origin_sha256':h,'history_entries_observed':scanned,'observed_at':now(),'census':'NAME_FIRST'}


def transaction(row,folder,allow_altered=True,return_path=None):
    """Idempotent per-run transaction; aliases from other active runs retain custody."""
    name=identifier(row['package_name']);rid=identifier(row['id']);h=row['origin_sha256']
    if len(h)!=64 or any(c not in '0123456789abcdef' for c in h):raise Boundary('ORIGIN_DIGEST_SCHEMA')
    root=folder.root('loom-weave');history=folder.root('history');ret=P(return_path) if return_path else root/('ret-'+name)
    if ret!=root/('ret-'+name) and not ret.is_relative_to(history):raise Boundary('RETURN_POINTER_SCOPE')
    rt=folder.state/'return-lifecycle'/rid/'v3';rt.mkdir(parents=True,exist_ok=True)
    with lease(folder.state/'lifecycle-v3-writer.lock'),lease(root/'.return-writer.lock'),lease(folder.state/'folder-writer.lock'):
        art,m=verified(ret,row);art['surface']='loom-weave' if ret.parent==root else 'history'
        key=digest(encoded({'run_id':rid,'origin':h,'return':art['sha256']}));jd=rt/key
        save(jd/'DELIVERY.json',{'schema':'bh/return-delivery/v3','state':'VERIFIED','run_id':rid,'origin_sha256':h,'artifact':art,'at':now()})
        aliases=set(x for x in [row.get('operator_name'),name] if isinstance(x,str) and P(x).name==x and not x.startswith('ret-'))
        source_rows=[];issues=[];moves=[];scan_count=0
        # BH_ORIGIN_CENSUS_NAME_FIRST_V1 — hashing every Loom root zip on each publish exceeds body/io budgets on 9p.
        stem=P(name).stem
        candidates=[]
        for p in root.iterdir():
            if p.suffix.lower()!='.zip' or p.name.startswith('ret-'):continue
            scan_count+=1
            if scan_count>12000:raise Boundary('ROOT_CENSUS_BUDGET')
            if p.name in aliases or p.name==name or p.name.startswith(stem):
                candidates.append(p)
        for p in candidates:
            if not regular(p) or p.is_symlink():
                if p.name in aliases:issues.append({'name':p.name,'code':'ALIAS_REGULAR_CUSTODY'})
                continue
            try:raw,i=stable_read(p)
            except (Boundary,OSError) as e:
                if p.name in aliases:issues.append({'name':p.name,'code':getattr(e,'code',type(e).__name__)})
                continue
            ph=digest(raw)
            if ph==h:aliases.add(p.name);source_rows.append((p,raw,list(i),'ORIGINAL'))
            elif p.name in aliases:
                other=_active_other(folder,row,ph)
                if other:issues.append({'name':p.name,'code':'ACTIVE_SUCCESSOR_CUSTODY','successor':other});continue
                if not allow_altered:issues.append({'name':p.name,'code':'ALTERED_ALIAS_CUSTODY_REVIEW'});continue
                source_rows.append((p,raw,list(i),'ALTERED_ALIAS'))
        for p,raw,i,kind in source_rows:
            ph=digest(raw)
            target=(history/'origins'/h/p.name) if kind=='ORIGINAL' else (history/'reconciliation'/h/ph/p.name)
            # Every release revalidates the same immutable ret bytes.
            verified(ret,row,art['sha256'])
            try:moves.append(_archive(p,target,raw,i,jd/(digest(p.name.encode())+'.json'),kind))
            except (Boundary,OSError) as e:issues.append({'name':p.name,'code':getattr(e,'code',type(e).__name__)})
        raw,origin_evidence=_history_origin(folder,row,ret)
        if raw is not None:
            if origin_evidence.get('kind')=='MONTHLY_ORIGIN':
                canonical=origin_evidence['source']
            else:
                cp=history/'origins'/h/name;publish_exact(cp,raw);canonical=str(cp)
            origin_evidence={**origin_evidence,'canonical_history':canonical,'state':'EXACT_ORIGIN_CUSTODY'}
        residual=[n for n in aliases if (root/n).exists() or (root/n).is_symlink()]
        if residual:issues.append({'code':'ROOT_ALIAS_RECONCILIATION','aliases':sorted(residual)})
        art,_=verified(ret,row,art['sha256']);art['surface']='loom-weave' if ret.parent==root else 'history'
        result={'schema':'bh/origin-return-transaction/v3','feature':FEATURE,'id':key,'run_id':rid,'origin_sha256':h,
          'state':'ARCHIVE_RECONCILIATION' if issues else ('ARCHIVED' if raw is not None or any(x['kind']=='ORIGINAL' for x in moves) else 'ORIGIN_ALREADY_EXTERNAL'),
          'return_artifact':art,'origin_custody':origin_evidence,'moves':moves,'boundaries':issues,'root_origin_aliases':sorted(residual),
          'observed_aliases':sorted(aliases),'root_identity':_identity(root),'receipt':str(jd/'COMMIT.json'),'at':now()}
        save(jd/'COMMIT.json',result);save(rt/'LATEST.json',result)
        return result


def projection(row,folder,base):
    candidate=folder.root('loom-weave')/('ret-'+str(row.get('package_name','')))
    try:
        art,_=verified(candidate,row)
        observed={**row,'state':'RETURN_READY','return_artifact':{**art,'surface':'loom-weave'},'return_surface':'loom-weave','execution_state':row.get('execution_state',row.get('state'))}
    except (OSError,Boundary,ValueError,KeyError,zipfile.BadZipFile):observed=base(row,folder)
    if observed.get('state')!='RETURN_READY':return observed
    rec=obj(folder.state/'return-lifecycle'/identifier(row['id'])/'v3/LATEST.json',{}) or {}
    art=observed.get('return_artifact') or {};root=folder.root('loom-weave')
    aliases=set(rec.get('observed_aliases',[]))|{row.get('operator_name'),row.get('package_name')}
    remaining=[n for n in aliases if isinstance(n,str) and P(n).name==n and ((root/n).exists() or (root/n).is_symlink())]
    same=rec.get('origin_sha256')==row.get('origin_sha256') and (rec.get('return_artifact') or {}).get('sha256')==art.get('sha256')
    if rec.get('state') in ACCEPT and same and not remaining:
        return {**observed,'origin_lifecycle':rec,'delivery_state':'PUBLISHED','lifecycle_state':'COMMITTED'}
    # BH_DISABLE_RETURN_RECONCILIATION_UI_V1 — Arthur: 「對帳」不需要；ret 已 verified 即 RETURN_READY。
    return {**observed,'origin_lifecycle':rec,
            'delivery_state':'PUBLISHED' if not remaining else 'ORIGIN_ALIAS_PENDING',
            'lifecycle_state':rec.get('state') or 'OBSERVED',
            'root_origin_aliases':remaining,
            'reconciliation_suppressed':True}


def install_lifecycle(ns):
    if ns.get('_SUBPO_LIFECYCLE_V3'):return
    base=ns['surface_projection'];ns['_SUBPO_LIFECYCLE_V3']=True
    ns['surface_projection']=lambda row,folder:projection(row,folder,base)
    ns['archive_delivered']=lambda row,folder:transaction(row,folder)
    ns['TERMINAL']=set(ns['TERMINAL'])|{'AWAITING_RECEIPT','BODY_COMPLETED'}
    def reconcile_all(jobs):
        # BH_DISABLE_RETURN_RECONCILIATION_UI_V1 — mass origin/ret reconcile removed (resurrects + 對帳中).
        return {'schema':'bh/reconcile-all/v1','state':'DISABLED','reason':'NO_RETURN_RECONCILIATION','rows':[],'at':now()}
    ns['reconcile_all']=reconcile_all


def install_artifact(ns):
    """CFCM archival enters the same verified transaction and common mutation lock."""
    def archive_origin(vault,origin_name,origin_sha,return_path,return_sha,run_id=None):
        from .folder import Folder
        row={'id':run_id or 'run-'+origin_sha,'origin_sha256':origin_sha,'package_name':origin_name}
        folder=Folder(vault)
        try:
            verified(return_path,row,return_sha)
            return transaction(row,folder)
        finally:folder.catalog.close()
    ns['archive_origin']=archive_origin
    def reconcile_root(vault):
        from .folder import Folder
        folder=Folder(vault);rows=[]
        try:
            for p in folder.root('loom-weave').glob('ret-*.zip'):
                try:
                    if p.name.startswith('ret-subPO-Goose-doctor-'):continue
                    with zipfile.ZipFile(p) as z:
                        names=[n for n in z.namelist() if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json')]
                        if len(names)!=1:continue
                        m=json.loads(z.read(names[0]))
                    row={'id':m.get('run_id') or 'run-'+m['origin_sha256'],'origin_sha256':m['origin_sha256'],'package_name':m['origin']}
                    if p.name!='ret-'+row['package_name']:continue
                    rows.append(transaction(row,folder))
                except Exception as e:rows.append({'path':str(p),'state':'RETURN_RECONCILIATION','code':getattr(e,'code',type(e).__name__)})
            return {'schema':'bh/artifact-root-reconciliation/v3','state':'PASS' if all(r.get('state') in ACCEPT for r in rows) else 'RETURN_RECONCILIATION','results':rows,'at':now()}
        finally:folder.catalog.close()
    ns['reconcile_root']=reconcile_root
    ns['prearchive_current_origin']=lambda vault,origin_sha:{'state':'AWAITING_RECEIPT','origin_sha256':origin_sha,'release_condition':'VERIFIED_RETURN_THEN_ORIGIN_TRANSACTION'}


def history_copy(history,name,expected):
    """A consumed artifact is addressed by immutable bytes in human-bus history."""
    # BH_HISTORY_COPY_NAME_FIRST_V1 — prefer exact/stem globs; never digest the whole history tree.
    history=P(history);stem=P(name).stem;candidates=[]
    if (history/name).is_file():candidates.append(history/name)
    candidates+=sorted(history.glob(stem+'.*.zip'))[:64]
    candidates+=sorted(history.glob('*'+name))[:64]
    seen=set();ordered=[]
    for p in candidates:
        try:rp=str(p.resolve())
        except OSError:rp=str(p)
        if rp in seen:continue
        seen.add(rp);ordered.append(p)
    for p in ordered:
        if regular(p) and not p.is_symlink() and not any(x.is_symlink() for x in p.parents):
            raw,_=stable_read(p,512*1024*1024)
            if digest(raw)==expected:return p
    return None


def install_bounded(ns):
    if ns.get('_SUBPO_LIFECYCLE_V3'):return
    ns['_SUBPO_LIFECYCLE_V3']=True;legacy_publish=ns['publish_io'];legacy_reconcile=ns['reconcile']
    def publish_io(spool,vault):
        from .folder import Folder
        spool=P(spool);vault=P(vault);plan=obj(spool/'PUBLICATION-PLAN.json',{}) or {}
        specs=plan.get('artifacts',[]);rs=[s for s in specs if s['kind']=='return']
        if len(rs)!=1:raise Boundary('RETURN_PUBLICATION_IDENTITY')
        spec=rs[0];src=spool/clean_rel(spec['local']);target=vault/clean_rel(spec['target']);raw,ident=stable_read(src,512*1024*1024)
        if digest(raw)!=spec['sha256']:raise Boundary('PUBLICATION_SOURCE_DIGEST')
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            m=json.loads(z.read(next(n for n in z.namelist() if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json'))))
        row=obj(state_home()/'runs'/identifier(plan['run_id'])/'run.json',{}) or {}
        row={**row,'id':plan['run_id'],'origin_sha256':plan['origin_sha256'],'package_name':m['origin']}
        manifest_bytes(raw,row)
        folder=Folder(vault)
        try:
            if target!=folder.root('loom-weave')/('ret-'+row['package_name']):raise Boundary('RETURN_TARGET_CUSTODY')
            history_path=None
            if not target.exists():history_path=history_copy(folder.root('history'),target.name,spec['sha256'])
            if history_path:
                verified(history_path,row,spec['sha256']);target=history_path
            else:
                with lease(folder.root('loom-weave')/'.return-writer.lock'):
                    publish_exact(target,raw)
            lifecycle=transaction(row,folder,return_path=target)
        finally:folder.catalog.close()
        # Each auxiliary delivery remains byte-identical and history-aware.
        suffix=spool/'aux-publication';artifacts=[];consumed=[]
        for s in specs:
            if s['kind']=='return':continue
            raw2=(spool/clean_rel(s['local'])).read_bytes()
            if digest(raw2)!=s['sha256']:raise Boundary('AUX_SOURCE_DIGEST')
            dest=clean_rel(s['target'])
            if (s['kind']=='thread' and dest.parts[0]!='Thread') or (s['kind']=='doctor' and dest.parts[0]!='Loom&Weave'):raise Boundary('AUX_TARGET_CUSTODY')
            # BH_NO_DOCTOR_BOUNDED_ON_LOOM_ROOT_V1 — do not aux-publish doctor stubs onto Loom root.
            if s['kind']=='doctor':
                old=history_copy(vault/'Loom&Weave/history',dest.name,s['sha256'])
                if old:
                    consumed.append({'kind':'doctor','state':'HISTORY_CONSUMED','target':str(old),'sha256':s['sha256']});continue
                consumed.append({'kind':'doctor','state':'SPOOL_ONLY','sha256':s['sha256'],
                                 'note':'doctor-bounded not published to Loom root'});continue
            local='files/'+str(len(artifacts))+'.zip';atomic(suffix/local,raw2);artifacts.append({**s,'local':local})
        save(suffix/'PUBLICATION-PLAN.json',{**plan,'artifacts':artifacts})
        legacy_publish(suffix,vault);aux=obj(suffix/'PUBLICATION-RECEIPT.json',{}) or {}
        state='PASS' if lifecycle['state'] in ACCEPT and aux.get('state')=='PASS' else 'AWAITING_RECEIPT'
        result={'schema':'bh/publication-with-origin-custody/v3','state':state,'rows':[{'state':'HISTORY_CONSUMED' if lifecycle['return_artifact'].get('surface')=='history' else 'PUBLISHED','kind':'return','target':str(target),'sha256':spec['sha256']},*aux.get('rows',[]),*consumed],'origin_lifecycle':lifecycle,'at':now()}
        save(spool/'PUBLICATION-RECEIPT.json',result)
    def commit_final(rd,row,artifact):
        pub=artifact.get('publication') or {};life=pub.get('origin_lifecycle') or {};published=pub.get('state')=='PASS' and life.get('state') in ACCEPT
        # The catalog terminal label requires destination and archival evidence together.
        delivered={**artifact}
        if published:delivered={**artifact,'path':life['return_artifact']['path'],'local_spool_path':artifact['path']}
        value={**row,'state':('RETURN_ARCHIVED' if life['return_artifact'].get('surface')=='history' else 'RETURN_READY') if published else 'AWAITING_RECEIPT','phase':'RETURN_SEALED' if published else 'LOCAL_RETURN_SEALED',
          'execution_outcome':artifact.get('outcome'),'return_artifact':delivered,'slot_held':artifact.get('liveness')=='UNKNOWN','execution_slot':False,
          'delivery_state':'PUBLISHED' if published else 'AWAITING_RECEIPT','origin_lifecycle':life,'liveness':artifact.get('liveness','UNKNOWN'),'completed_at':now()}
        save(P(rd)/'run.json',value)
        cancel=obj(P(rd)/'cancellation.json',{}) or {}
        if cancel:save(P(rd)/'cancellation.json',{**cancel,'state':'FINALIZED','stop_state':artifact.get('liveness'),'return_sha256':artifact['sha256']})
    def reconcile(rd):
        # BH_DISABLE_RETURN_RECONCILIATION_UI_V1 — never re-deliver sealed returns (resurrect + 對帳中).
        rd=P(rd);row=obj(rd/'run.json',{}) or {};old=(obj(rd/'BOUNDED-FINAL.json',{}) or {})
        art=old or row.get('return_artifact') or {}
        if art.get('sha256') or art.get('state')=='VERIFIED':
            return {**art,'state':'VERIFIED','reconcile':'DISABLED_NO_REPUBLISH','at':now()}
        return {'state':'PASS','reconcile':'DISABLED','reason':'NO_RETURN_RECONCILIATION','at':now()}
    old_abort=ns['abort_request']
    def abort_request(jobs,rid,original):
        # Do not spawn finale-reconcile republish on abort of sealed runs.
        row=jobs.read(rid) or {}
        if row.get('return_artifact') or row.get('phase') in {'RETURN_SEALED','LOCAL_RETURN_SEALED'}:
            return {'state':'PASS','reconcile':'DISABLED','run_id':rid,'at':now()}
        return old_abort(jobs,rid,original)
    ns.update(publish_io=publish_io,commit_final=commit_final,reconcile=reconcile,abort_request=abort_request)
