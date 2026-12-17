#!/usr/bin/env python3
"""Node-local EP CLI binding to the accepted node-b PostgreSQL authority."""
from pathlib import Path
import fcntl,json,os,subprocess,sys
cfg=json.loads(Path(__file__).with_name("runtime.json").read_text())
# A CLI release selects its own parser and DB code. Site-local operations retain
# their machine settings, existing audit paths, watch dashboard and operator verbs.
args = sys.argv[1:]
repo = Path(cfg["repo_root"])
if "site_runtime_root" in cfg:
    site_root = Path(cfg["site_runtime_root"])
    group = args[0] if args else ""
    verb = args[1] if len(args) > 1 else ""
    group_help = group in cfg["merged_commands"] and verb in ("", "-h", "--help")
    merged = (group in ("", "-h", "--help", "observe") or group_help
              or verb in cfg["merged_commands"].get(group, ()))
    if not merged:
        repo = site_root
env=os.environ.copy()
if "site_runtime_root" in cfg and repo != site_root:
    env.setdefault("EP_SLOT_CONFIG_DIR", str(site_root / "configs"))
    env.setdefault("WORK_ROOT", str(site_root.parents[1]))
if cfg.get("passfile"): env["PGPASSFILE"]=cfg["passfile"]
port=str(cfg["local_port"])
if cfg["transport"]=="ssh-local-forward":
    state=Path(cfg["state_root"]);state.mkdir(parents=True,exist_ok=True,mode=0o700)
    control=str(state/"node-b.sock")
    with (state/"tunnel.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        status=subprocess.run(["ssh","-S",control,"-O","check",cfg["ssh_host"]],capture_output=True,text=True,timeout=12)
        if status.returncode:
            # PO-Heron r1448（PR-PO-Heron-126，11-23）：關機留下的舊控制檔會讓新 master 掛不上、卻佔住埠；先清舊檔與孤兒 master 再開。
            try: os.unlink(control)
            except FileNotFoundError: pass
            for proc in Path("/proc").iterdir():
                if not proc.name.isdigit(): continue
                try: argv=(proc/"cmdline").read_bytes().split(b"\0")
                except OSError: continue
                if argv and argv[0].endswith(b"ssh") and b"-M" in argv and control.encode() in argv:
                    try: os.kill(int(proc.name),15)
                    except OSError: pass
            import time; time.sleep(0.5)
            start=subprocess.run(["ssh","-M","-S",control,"-o","ControlPersist=300","-o","ServerAliveInterval=30","-o","ServerAliveCountMax=3","-o","ExitOnForwardFailure=yes","-o","BatchMode=yes","-o","ConnectTimeout=10","-fN","-L",f"<IP>:{port}:<IP>:5432",cfg["ssh_host"]],capture_output=True,text=True,timeout=25)
            if start.returncode:
                sys.stderr.write("EP_AUTHORITY_TUNNEL_FAILED: "+start.stderr);sys.exit(start.returncode)
for k,v in {"EXP_PGHOST":"<IP>","PGHOST":"<IP>","EXP_PGPORT":port,"PGPORT":port,"EXP_PGDATABASE":"ExperimentPipeline-database","PGDATABASE":"ExperimentPipeline-database","EXP_PGUSER":"arthur0824hao","PGUSER":"arthur0824hao","EXP_PGCONNECT_TIMEOUT":"5","EP_ROOT":str(repo)}.items():
    env[k]=v
env["PYTHONPATH"]=os.pathsep.join([str(repo),str(repo/"ep/cli"),str(repo/"ep/engine"),str(repo/"ep/dashboard"),env.get("PYTHONPATH","")])
args=sys.argv[1:]
if args and args[0] in ("--watch","watch"):
    command=[cfg["python"],str(repo/"pipeline/experiments.py"),"--watch",*args[1:]]
elif args and args[0] in ("--web","web"):
    command=["bash",str(repo/"scripts/ep-web.sh"),*args[1:]]
else:
    command=[cfg["python"],"-m","ep.cli.ep",*args]
os.chdir(repo)
if args in (["experiment", "--help"], ["experiment", "-h"]):
    code = subprocess.run(command, env=env).returncode
    if code == 0:
        print("\nSite-local experiment commands available via this entry: set-memory")
    sys.exit(code)
os.execve(command[0],command,env)
