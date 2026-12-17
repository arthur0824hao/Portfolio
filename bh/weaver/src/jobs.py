from __future__ import annotations
import concurrent.futures, importlib.machinery, threading, importlib.util, io, json, os, pathlib, re, shutil, signal, subprocess, sys, time, zipfile
from .core import *
from .cfcm_config import lock_path,cfg_int
from .folder import Folder
from . import releases
ACTIVE={'RESERVED','RUNNING','ABORTING','FINALIZING'}
def run_id(h):return 'run-'+h

def process_id(pid):
    try:
        t=P('/proc',str(pid),'stat').read_text();t=t[t.rfind(')')+2:].split()
        return {'pid':int(pid),'start':t[19],'pgid':int(t[2]),'state':t[0],'boot':P('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError,IndexError,ValueError):return None

def matches(a):
    b=process_id(a.get('pid',0)) if a else None
    return b is not None and b.get('state')!='Z' and all(a.get(k)==b.get(k) for k in ('pid','start','pgid','boot'))

def stop(a,sig=signal.SIGTERM):
    if not matches(a):return {'state':'QUIESCENT_OR_IDENTITY_RECONCILIATION'}
    if a['pid']!=a['pgid'] or a['pgid']==os.getpgrp():return {'state':'UNKNOWN','gate':'OWNED_GROUP_SCOPE'}
    try:os.killpg(a['pgid'],sig);return {'state':'SIGNAL_SENT','signal':sig}
    except ProcessLookupError:return {'state':'QUIESCENT'}

class Jobs:
    def __init__(self,vault,state=None):self.state=P(state or state_home());self.folder=Folder(vault,self.state)
    def path(self,rid):return self.state/'runs'/identifier(rid)
    def read(self,rid):return obj(self.path(rid)/'run.json')
    def raw_rows(self):
        # Ledgers are re-parsed only when their stat identity changes (2.5.152): every
        # maintenance tick, admission pass and UI read parsed all ~1000 run.json files
        # (~0.5s CPU each). Callers get a fresh top-level dict per row; nested values are
        # shared with the cache and must be treated as read-only (callers copy with {**row}).
        root=self.state/'runs';result=[]
        lock=self.__dict__.setdefault('_raw_lock',threading.Lock())
        with lock:
            cache=self.__dict__.get('_raw_cache',{});fresh={}
            for p in sorted(root.glob('*/run.json')):
                try:st=p.stat()
                except OSError:continue
                key=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
                hit=cache.get(p)
                if hit and hit[0]==key:v=hit[1]
                else:
                    try:v=obj(p)
                    except Boundary:v=None
                fresh[p]=(key,v)
                if v:result.append(dict(v))
            self._raw_cache=fresh
        return result
    def observe(self,row,include_progress=True):
        from .lifecycle import surface_projection
        from .progress import view
        projected=surface_projection(row,self.folder)
        metabolism_receipt=obj(self.path(row['id'])/'METABOLISM.json',{})
        if metabolism_receipt:projected['metabolism']=metabolism_receipt
        if include_progress:
            try:projected['progress']=view(projected,self.path(row['id']),self.folder)
            except Exception as e:projected['progress']={'fraction':None,'coverage':'PROGRESS_READBACK','code':getattr(e,'code',type(e).__name__)}
        try:
            from .bounded_await import summary as human_summary
            projected['human_actions']=human_summary(self.folder.vault,row['id'])
        except Exception as exc:
            projected['human_actions']={'state':'READBACK','code':getattr(exc,'code',type(exc).__name__),'total':0}
        return projected
    def rows(self):
        from . import intents
        rows=[self.observe(r) for r in self.raw_rows()]
        known={r['id'] for r in rows}
        rows.extend(intents.public(r) for r in intents.pending(self.state) if r['id'] not in known)
        return rows
    def submit(self,name,expected_sha,required_owner=None):
        from .ef_runtime import submit
        return submit(self,name,expected_sha,required_owner)
    def launch(self,row):
        from .ef_runtime import launch
        return launch(self,row)
    def promote(self):
        from .admission import promote
        return promote(self)
    def abort(self,rid):
        rd=self.path(rid)
        with lease(rd/'run.lock'):
            row=self.read(rid)
            if not row:
                from . import intents
                i=intents.read(self.state,rid)
                if i and i['state'] in {'READY_UPDATE','RESUME_READY','SOURCE_RECONCILIATION'}:
                    v={**i,'state':'CANCELLED','effect_started':False,'cancelled_at':now()};save(intents.root(self.state)/(rid+'.json'),v);return v
                raise Boundary('RUN_IDENTITY')
            if row['state'] in {'RETURN_READY','RECOVERY_REQUIRED'} and not row.get('slot_held'):return {'state':'ALREADY_TERMINAL','run_id':rid,'return':row.get('return_artifact')}
            old=obj(rd/'cancellation.json')
            if old:return old
            value={'schema':'bh/cancellation/v1','id':'abort-'+row['origin_sha256'],'run_id':rid,'origin_sha256':row['origin_sha256'],'state':'REQUESTED','created_at':now()}
            save(rd/'cancellation.json',value);journal(rd,'ABORT_REQUESTED',request=value['id'])
            if row['state']=='QUEUED':row['state']='RESERVED';save(rd/'run.json',row);self.launch(row)
            return value

def native_bridge(native,rd):
    p=P(native['path'])
    if sha(p)!=native['sha256']:raise Boundary('NATIVE_PIN_CHANGED')
    raw=p.read_text();marker='\nif __name__ == "__main__":'
    if marker not in raw:raise Boundary('NATIVE_BRIDGE_COMPATIBILITY')
    needed=['target_launch','repack_remote','remote_supervisor','remote_fabric','main','run']
    tree=__import__('ast').parse(raw);defs={n.name for n in tree.body if isinstance(n,(__import__('ast').FunctionDef,__import__('ast').AsyncFunctionDef))}
    if not set(needed)<=defs:raise Boundary('NATIVE_BRIDGE_INTERFACE',sorted(set(needed)-defs))
    h=P(__file__).with_name('native_hook.txt').read_text()
    folder=P(rd)/'native-engine';folder.mkdir(exist_ok=True)
    for q in p.parent.glob('*.py'):
        if regular(q):atomic(folder/q.name,q.read_bytes(),0o700)
    embedded='import types as _r_types\n'
    for modname,filename in [('_R_COMPAT','capsule_compat.py'),('_R_DISPATCH','dispatch_budget.py')]:
        code=P(__file__).with_name(filename).read_text()
        embedded+=modname+'=_r_types.ModuleType('+repr(modname)+')\nexec('+repr(code)+','+modname+'.__dict__)\n'
    body=raw.rsplit(marker,1)[0]+'\n'+embedded+h+'\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
    target=folder/'weaver';atomic(target,body.encode(),0o700)
    check=subprocess.run([sys.executable,str(target),'--self-test'],capture_output=True,timeout=15,env={**os.environ,'WEAVER_SELF_UPDATED':'1','WEAVER_EPHEMERAL_EXECUTOR':'1'})
    if check.returncode or b'WEAVER_SELF_TEST=PASS' not in check.stdout:raise Boundary('NATIVE_BRIDGE_SELF_TEST',safe(check.stderr.decode(errors='replace')[-600:]))
    save(P(rd)/'NATIVE-CURRENTNESS.json',{'native':native,'adapter_sha256':sha(P(__file__).with_name('native_hook.txt')),'adapter_modules':{n:sha(P(__file__).with_name(n)) for n in ['capsule_compat.py','dispatch_budget.py']},'run_pinned_sha256':sha(target),'scope':'EXACT_NATIVE_PLUS_RUN_CONTROL_ADAPTER','self_test':'PASS'})
    return target

def remote_abort(bridge,origin,rd):
    """Resolve exact native run roots; signal only the bridge's registered process groups."""
    loader=importlib.machinery.SourceFileLoader('_bh_native_abort_'+digest(str(rd).encode())[:10],str(bridge));spec=importlib.util.spec_from_loader(loader.name,loader);m=importlib.util.module_from_spec(spec);sys.modules[loader.name]=m;loader.exec_module(m)
    w,_,_,h=m.load_package(P(origin));_,coord=m.coordinator_info(w);crd=m.remote_run_dir(w,h,coord)
    targets=[('coordinator',coord['ssh_alias'],crd)]
    for machine in w['machines']:
        mid=machine['id'];r=machine['route'];p=str(pathlib.PurePosixPath(crd)/'targets'/mid) if mid==w['coordinator']['machine'] else m.remote_run_dir(w,h,r)
        targets.append((mid,r['ssh_alias'],p))
    import shlex
    def one(x):
        name,alias,p=x;cmd=' '.join(shlex.quote(s) for s in ['python3',str(pathlib.PurePosixPath(p)/'weaver'),'--resident-abort',p,h])
        try:
            from .dispatch_budget import run as bounded_run
            argv=[sys.executable,str(pathlib.PurePosixPath(p)/'weaver'),'--resident-abort',p,h] if alias=='__weaver_local__' else ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=4',alias,cmd]
            r=bounded_run(argv,capture_output=True,timeout=10,audit_path=P(rd)/'dispatch-audit.jsonl')
            value=json.loads(r.stdout.decode().splitlines()[-1]) if r.returncode==0 else {'state':'UNKNOWN','gate':'TARGET_CONTROL_READBACK'}
            return name,value
        except Exception as e:return name,{'state':'UNKNOWN','gate':type(e).__name__}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8,len(targets))) as pool:rows=dict(pool.map(one,targets))
    save(P(rd)/'TARGET-STOP-RECEIPTS.json',rows);return rows

def snapshot(vault,dest):
    from .harness_context import inject_base,capture_tree
    base=inject_base(vault,P(dest)/'HARNESS',phase='execution-snapshot')
    if not base.get('revision_id'):
        files,coverage=capture_tree(P(vault)/'Harness')
        for rel,raw in files.items():atomic(P(dest)/'HARNESS'/clean_rel(rel),raw)
        base.update(files={rel:digest(raw) for rel,raw in files.items()},coverage=base.get('coverage',[])+coverage)
    save(P(dest)/'CUSTODY.json',base);return base


def verify_return(path,origin_name,origin_sha):
    with zipfile.ZipFile(path) as z:
        if len(z.infolist())>15000 or sum(i.file_size for i in z.infolist())>512*1024*1024:raise Boundary('RETURN_CAPTURE_BUDGET')
        members=[n for n in z.namelist() if not n.endswith('/')]
        names=[n for n in members if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json')]
        if len(names)!=1:raise Boundary('RETURN_MANIFEST_IDENTITY')
        m=json.loads(z.read(names[0]));chapter=names[0].split('/')[0]
        if m.get('origin')!=origin_name or m.get('origin_sha256')!=origin_sha:raise Boundary('RETURN_ORIGIN_IDENTITY')
        if len(members)!=len(set(members)) or set(members)!={chapter+'/'+p for p in m['files']}|set(names):raise Boundary('RETURN_FILE_COVERAGE')
        for rel,h in m['files'].items():
            clean_rel(rel)
            if digest(z.read(chapter+'/'+rel))!=h:raise Boundary('RETURN_DIGEST',rel)
        if z.testzip():raise Boundary('RETURN_CRC')
        return m

def finalize(row,rd,meta,root,outcome,gate=None):
    root=P(root);rd=P(rd);w=meta['weave'];h=meta['sha256']
    native_ret=rd/'native-input'/w['return_package']
    if native_ret.is_file():
        try:
            verify_return(native_ret,w['origin_package'],h)
            with zipfile.ZipFile(native_ret) as z:
                for n in z.namelist():
                    rel=pathlib.PurePosixPath(n).parts[1:]
                    if not rel:continue
                    if rel[0] in {'returns','results','return-evidence'}:
                        b=z.read(n)
                        if len(b)<=8*1024*1024:atomic(root/'native-return'/P(*rel),b)
            save(root/'return-evidence/NATIVE-RETURN.json',{'state':'VERIFIED','sha256':sha(native_ret),'origin_sha256':h})
        except Exception as e:save(root/'return-evidence/NATIVE-RETURN.json',{'state':'UNKNOWN','gate':getattr(e,'code',type(e).__name__)})
    snapshot(row['vault'],root/'return-evidence/harness-current',row.get('owner_goose'))
    from .guide_resolver import capture as capture_guide
    try:capture_guide(row['vault'],root,root/'return-evidence/guide')
    except Exception as exc:save(root/'return-evidence/guide/GUIDE-RESOLUTION.json',{'state':'WARNING','code':getattr(exc,'code',type(exc).__name__)})
    for src in [rd/'NATIVE-COMPATIBILITY.json',rd/'AUTO-ROUTE-BINDINGS.json',rd/'MACHINE-BINDING.json',rd/'dispatch-audit.jsonl']:
        if regular(src):atomic(root/'return-evidence/dispatch'/src.name,src.read_bytes()[-2*1024*1024:])
    from . import inbox_pg
    try:
        envelope=obj(root/'PACKAGE-ENVELOPE.json',{})
        injection=inbox_pg.context_for_return(row['vault'],root,row,w,envelope)
    except Exception as e:
        injection={'state':'PARTIAL','target':'UNSCOPED','coverage':[getattr(e,'code',type(e).__name__)],'items':[]}
        save(root/'return-evidence/BH-CONTEXT/INJECTION-MANIFEST.json',injection)
    try:
        from .persona import compose as compose_persona
        persona=compose_persona(row['vault'],root,row,w,envelope if 'envelope' in locals() else {},injection)
        injection={**injection,'persona':{'state':persona.get('state'),'target_goose':persona.get('target_goose'),'manifest':'return-evidence/persona/INJECTION-MANIFEST.json'}}
    except Exception as exc:
        persona={'state':'PARTIAL','code':getattr(exc,'code',type(exc).__name__)}
        save(root/'return-evidence/persona/INJECTION-MANIFEST.json',persona)
    for n in ['audit.events.jsonl','NATIVE-CURRENTNESS.json','TARGET-STOP-RECEIPTS.json','cancellation.json','run.json','DEPLOYMENT.json']:
        p=rd/n
        if p.is_file():atomic(root/'return-evidence/resident'/n,p.read_bytes())
    # Both normal and emergency returns explicitly name process/window coverage.
    cleanups=list((root/'native-return').rglob('HERDR-CLEANUP.json'))
    deployment=w.get('resident_deployment') or w.get('resident_maintenance') or meta.get('context_only')
    closure={'state':'PASS','windows':[],'reason':'RESIDENT_DEPLOYMENT_USES_OWNED_DETACHED_PROCESSES'} if deployment else (obj(cleanups[0]) if cleanups else {'state':'PARTIAL','gate':'TARGET_WINDOW_READBACK','no_replay':True})
    if not deployment and closure.get('state')!='PASS' and (rd/'native-process.json').exists():
        try:
            from .window_lifecycle import close_run
            closure=close_run(row,rd,meta)
        except Exception as exc:closure={**closure,'reconcile_warning':getattr(exc,'code',type(exc).__name__)}
    save(root/'return-evidence/HERDR-CLEANUP.json',closure)
    audit={'schema':'bh/resident-audit/v1','outcome':outcome,'gate':gate,'cleanup':closure,'execution_acceptance':'OWNING_COMPONENT_RECEIPTS','clock':'PER_PROCESS_MONOTONIC_SPANS','at':now()}
    save(root/'audit.json',audit);atomic(root/'audit.log',('Weaver resident\noutcome='+outcome+'\ncoverage='+closure['state']+'\n').encode())
    save(root/'pm-result.json',{'state':outcome,'gate':gate,'origin_sha256':h,'cleanup':closure['state'],'acceptance':'SOURCE_PROVIDER_RUNTIME_UI_SEPARATE'})
    try:
        from .diagnostics import collect
        diagnostic=collect(row,rd,meta,root,outcome,gate,closure,injection)
        save(root/'audit.json',{**audit,'diagnostics':'return-evidence/diagnostics/INDEX.json','warnings':'warnings.json','capture_bytes':diagnostic['collected_bytes']})
    except Exception as exc:
        save(root/'return-evidence/diagnostics/INDEX.json',{'schema':'bh/weaver-return-diagnostics/v1','state':'PARTIAL','code':getattr(exc,'code',type(exc).__name__),'outcome':outcome,'gate':gate,'log_source':str(rd)})
        save(root/'warnings.json',{'items':[{'code':'DIAGNOSTIC_CAPTURE','detail':type(exc).__name__,'severity':'WARNING'}]})
    try:
        from .bounded_await import export as export_human
        human_export=export_human(row['vault'],row['id'],root)
        save(root/'return-evidence/ARTHUR-HUMAN-CUSTODY.json',human_export)
    except Exception as exc:
        save(root/'return-evidence/ARTHUR-HUMAN-CUSTODY.json',{'state':'PARTIAL','code':getattr(exc,'code',type(exc).__name__)})
    from .ret_context import emit as emit_context
    emit_context(row,rd,meta,root,outcome,gate,closure,injection)
    target=Folder(row['vault'],rd.parent.parent).root('loom-weave')/w['return_package'];target.parent.mkdir(parents=True,exist_ok=True)
    with lease(lock_path('return-writer','global')):
        prior=None
        if target.exists():
            prior=sha(target)
            with zipfile.ZipFile(target) as priorzip:
                manifests=[n for n in priorzip.namelist() if n.count('/')==1 and n.endswith('/RETURN-MANIFEST.json')]
                if len(manifests)!=1:raise Boundary('PRIOR_SURFACE_RETURN_IDENTITY')
                declared=json.loads(priorzip.read(manifests[0]))
            oldm=verify_return(target,declared['origin'],declared['origin_sha256'])
            archive=target.parent/'history'/(target.stem+'.'+prior[:12]+'.zip')
            if not archive.exists():atomic(archive,target.read_bytes())
            if sha(archive)!=prior:raise Boundary('PRIOR_SURFACE_CUSTODY')
        staging=target.with_name('.'+target.name+'.'+str(os.getpid()))
        manifest={'schema':'bh/weave-return/v4','origin':w['origin_package'],'origin_sha256':h,'return':w['return_package'],'outcome':outcome,'coverage':'PARTIAL' if closure['state']!='PASS' or gate or injection.get('state')!='PASS' else 'CAPTURED','supersedes_sha256':prior,'files':{},'capture_omissions':[],'at':now()}
        try:
            with zipfile.ZipFile(staging,'w',zipfile.ZIP_DEFLATED) as z:
                for p in sorted(root.rglob('*')):
                    if not regular(p) or '__pycache__' in p.parts:continue
                    rel=p.relative_to(root).as_posix()
                    if rel=='RETURN-MANIFEST.json':continue
                    if p.stat().st_size>16*1024*1024:
                        manifest['capture_omissions'].append({'path':rel,'state':'FILE_BUDGET','bytes':p.stat().st_size,'source_retained':str(p)});manifest['coverage']='PARTIAL';continue
                    b=p.read_bytes()
                    if rel.startswith(('return-evidence/','native-return/')) and p.suffix in {'.json','.jsonl','.md','.log','.txt'}:
                        from .diagnostics import sanitize_text
                        b=sanitize_text(b.decode(errors='replace')).encode()
                    z.writestr(meta['chapter']+'/'+rel,b);manifest['files'][rel]=digest(b)
                z.writestr(meta['chapter']+'/RETURN-MANIFEST.json',encoded(manifest))
            verify_return(staging,w['origin_package'],h)
            from .ret_context import validate as validate_context
            context_receipt=validate_context(staging)
            with staging.open('rb') as complete:os.fsync(complete.fileno())
            os.replace(staging,target);sync_dir(target.parent)
            try:
                from .vault_sync import mark_dirty
                mark_dirty(row['vault'],str(target.relative_to(P(row['vault']))),'RETURN_PUBLISHED')
            except Exception:pass
        finally:staging.unlink(missing_ok=True)
    save(rd/'RET-ONLY-CONSUMER.json',context_receipt)
    artifact={'path':str(target),'sha256':sha(target),'state':'VERIFIED','coverage':manifest['coverage'],'ret_context':context_receipt}
    try:artifact['context_delivery']=inbox_pg.record_verified(root,artifact)
    except Exception as e:artifact['context_delivery']={'state':'PARTIAL','gate':getattr(e,'code',type(e).__name__)}
    from .lifecycle import archive_delivered
    try:artifact['origin_archive']=archive_delivered({**row,'state':'RETURN_READY','return_artifact':artifact},Folder(row['vault'],rd.parent.parent))
    except Exception as e:artifact['origin_archive']={'state':'ARCHIVE_RECONCILIATION','code':getattr(e,'code',type(e).__name__)}
    try:
        from .backend import persist
        artifact['backend_custody']=persist(row['vault'],rd,artifact,root)
    except Exception as exc:artifact['backend_custody']={'state':'PARTIAL','code':getattr(exc,'code',type(exc).__name__)}
    return artifact

def worker(rid):
    jobs=Jobs(config()['vault']);rd=jobs.path(rid);row=jobs.read(rid)
    if not row:return 2
    def set_phase(name,**extra):
        nonlocal row
        current=jobs.read(rid) or row
        current.update(state='RUNNING',phase=name,phase_at=now(),started_at=current.get('started_at') or now(),effect_started=True,**extra)
        save(rd/'run.json',current);journal(rd,'RUN_PHASE',phase=name);row=current;return current
    set_phase('PREPARING_PACKAGE')
    try:meta=package(row['origin'])
    except Boundary as exc:
        from .soft_checks import diagnostic_meta
        meta=diagnostic_meta(row['origin'],exc)
    set_phase('BINDING_MACHINE')
    try:
        from .machine_binding import normalize_meta
        meta,binding=normalize_meta(meta,row);save(rd/'MACHINE-BINDING.json',binding)
        save(rd/'AUTO-ROUTE-BINDINGS.json',{'schema':'bh/auto-route-bindings/v2','origin_sha256':meta.get('sha256'),'bindings':{k:v.get('route',{}).get('work_root') for k,v in binding.get('bindings',{}).items() if v.get('route',{}).get('work_root')},'machine_binding':binding,'at':now()})
    except Exception as exc:
        save(rd/'MACHINE-BINDING.json',{'schema':'bh/machine-binding/v1','state':'WARNING','code':getattr(exc,'code',type(exc).__name__),'at':now()})
    from .soft_checks import record
    record(rd,meta)
    set_phase('EXTRACTING_PACKAGE')
    root=extract_verified(meta,rd/'capsule'/meta['chapter']);outcome='UNKNOWN';gate=None;p=None
    set_phase('INITIALIZING_ACTIONS')
    try:
        from .bounded_await import initialize as initialize_await
        initialize_await(row['vault'],row,obj(root/'LOOM.json',{}))
    except Exception as exc:
        journal(rd,'BOUNDED_AWAIT_INITIALIZE',code=getattr(exc,'code',type(exc).__name__),detail=str(exc)[:200])
    set_phase('WAITING_WORKER_LOCK')
    with lease(rd/'worker.lock',blocking=False):
        set_phase('CAPTURING_HARNESS')
        snapshot(row['vault'],root/'return-evidence/harness-at-ingress')
        set_phase('STARTING_FABRIC')
        save(rd/'PROGRESS-PLAN.json',{'origin_sha256':meta['sha256'],'run_id':rid,'playbook':obj(root/'PLAYBOOK.json',{})})
        try:
            if (rd/'cancellation.json').exists():raise Boundary('ABORT_BEFORE_START')
            if meta.get('context_only'):
                outcome='DIAGNOSTIC';gate=None
                save(root/'results/selection.json',{'state':'DIAGNOSTIC','effect_started':False,'warnings':meta.get('warnings',[]),'disposition':'RETURN_WITH_CONTEXT'})
            elif meta['weave'].get('resident_deployment') or meta['weave'].get('resident_maintenance'):
                from .deploy import execute
                result=execute(meta,root,rd);save(rd/'DEPLOYMENT.json',result);outcome=result['state'];gate=result.get('gate')
            else:
                native=row.get('selected_native') or releases.find_native();bridge=native_bridge(native,rd)
                inp=rd/'native-input'/meta['weave']['origin_package'];atomic(inp,meta['raw'])
                set_phase('EXECUTING')
                with (rd/'native.log').open('ab') as log:
                    from .dispatch_budget import spawn
                    p=spawn([sys.executable,str(bridge),str(inp)],audit_path=rd/'dispatch-audit.jsonl',stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,env={**os.environ,'WEAVER_SELF_UPDATED':'1','WEAVER_EPHEMERAL_EXECUTOR':'1','PYTHONDONTWRITEBYTECODE':'1','BH_RESIDENT_PROGRESS_ROOT':str(rd),'BH_RESIDENT_PROGRESS_ORIGIN':meta['sha256'],'BH_RESIDENT_PROGRESS_RUN':rid})
                ident=process_id(p.pid);save(rd/'native-process.json',ident or {'pid':p.pid})
                limit=time.monotonic()+int(config().get('max_run_seconds',1800))
                while p.poll() is None:
                    if (rd/'cancellation.json').exists() or time.monotonic()>limit:
                        if not (rd/'cancellation.json').exists():jobs.abort(rid)
                        row['state']='ABORTING';save(rd/'run.json',row)
                        remote_abort(bridge,inp,rd);stop(ident)
                        try:p.wait(timeout=6)
                        except subprocess.TimeoutExpired:stop(ident,signal.SIGKILL);p.wait(timeout=3)
                        outcome='ABORTED';gate='POSSIBLE_STARTED_EFFECTS_RECONCILIATION';break
                    time.sleep(.2)
                else:outcome='EXECUTED' if p.returncode==0 else 'UNKNOWN';gate=None if p.returncode==0 else 'NATIVE_RUNTIME_RETURN'
                if outcome=='EXECUTED':
                    native_ret=rd/'native-input'/meta['weave']['return_package']
                    if native_ret.is_file():
                        try:
                            verify_return(native_ret,meta['weave']['origin_package'],meta['sha256'])
                            with zipfile.ZipFile(native_ret) as z:
                                names=[n for n in z.namelist() if n.endswith('/returns/controller.return.json')]
                                if names:
                                    ctrl=json.loads(z.read(names[0]))
                                    if ctrl.get('state') in {'GATE','UNKNOWN'}:outcome=ctrl['state'];gate=ctrl.get('gate')
                        except Exception as exc:outcome='UNKNOWN';gate=getattr(exc,'code','NATIVE_RETURN_RECONCILIATION')
                    else:outcome='UNKNOWN';gate='NATIVE_RETURN_READBACK'
                journal(rd,'NATIVE_TERMINAL',rc=p.returncode,state=outcome)
        except BaseException as e:
            outcome='ABORTED' if (rd/'cancellation.json').exists() else 'UNKNOWN';gate=getattr(e,'code',type(e).__name__);journal(rd,'WORKER_BOUNDARY',state=outcome,gate=gate,detail=str(e)[:300])
        row.update(state='FINALIZING',execution_outcome=outcome,gate=gate);save(rd/'run.json',row)
        try:
            artifact=finalize(row,rd,meta,root,outcome,gate);row.update(state=('BODY_COMPLETED' if os.environ.get('BH_BF_CHILD')=='1' else 'RETURN_READY'),return_artifact=artifact,completed_at=now(),slot_held=False,execution_slot=False,reconciliation_pending=outcome in {'ABORTED','UNKNOWN'});save(rd/'run.json',row)
            journal(rd,'RETURN_VERIFIED',artifact=artifact)
        except Exception as e:
            row.update(state='RECOVERY_REQUIRED',gate=getattr(e,'code',type(e).__name__));save(rd/'run.json',row)
        try:jobs.promote()
        except Exception as exc:journal(rd,'PROMOTE_RECONCILIATION',code=getattr(exc,'code',type(exc).__name__))
        # The run-pinned one-time adapter is disposable after a verified return; snapshots and selected CLI persist.
        if row['state']=='RETURN_READY':
            engine=rd/'native-engine'
            if engine.exists():shutil.rmtree(engine)
    jobs.promote();return 0

# BH_FIXED_ABI_WORKER_V1
_ABI_LEGACY_WORKER=worker
def worker(rid):
    from .fixed_abi import worker_select
    return worker_select(rid,_ABI_LEGACY_WORKER)


# SUBPO_BOUNDED_FINALE_V1
def _bf_root_environment(state):
    env={**os.environ,'BH_RESIDENT_STATE':str(state)}
    env.pop('BH_BF_CHILD',None);env.pop('BH_BF_RUN_DIR',None)
    return env
_BF_BODY_WORKER = worker
_BF_LEGACY_FINALIZE = finalize
_BF_ABORT = Jobs.abort
def worker(rid):
    if os.environ.get('BH_BF_CHILD') == '1':
        return _BF_BODY_WORKER(rid)
    from .bounded_finale import supervise
    return supervise(rid)
def finalize(row,rd,meta,root,outcome,gate=None):
    if os.environ.get('BH_BF_CHILD') == '1':
        from .bounded_finale import legacy_captured
        return legacy_captured(row,rd,meta,root,outcome,gate)
    return _BF_LEGACY_FINALIZE(row,rd,meta,root,outcome,gate)
def _bounded_abort(self,rid):
    from .bounded_finale import abort_request
    return abort_request(self,rid,_BF_ABORT)
Jobs.abort = _bounded_abort

# WEAVER_GOVERNED_INJECTION_V1
def snapshot(vault,dest,owner=None):
    from .injection_profiles import capture
    return capture(vault,dest,owner,release_root=P(__file__).resolve().parents[1])

# BEGIN BH_REQUEST_FIRST_IR58
_IR58_native_submit = Jobs.submit
def _ir58_submit(self, *args, **kwargs):
    from .ir58.native import submit as _ir58_submit_impl
    return _ir58_submit_impl(_IR58_native_submit, self, *args, **kwargs)
Jobs.submit = _ir58_submit
_IR58_native_worker = worker
def worker(*args, **kwargs):
    from .ir58.native import worker as _ir58_worker
    from . import core as _ir58_core
    return _ir58_worker(_IR58_native_worker, _ir58_core, *args, **kwargs)
# END BH_REQUEST_FIRST_IR58
