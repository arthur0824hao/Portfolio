#!/usr/bin/env python3
"""Node-local EP CLI binding to the accepted node-b PostgreSQL authority."""
from pathlib import Path
import fcntl,json,os,subprocess,sys
cfg=json.loads(Path(__file__).with_name("runtime.json").read_text())
repo=Path(cfg["repo_root"])
env=os.environ.copy()
if cfg.get("passfile"): env["PGPASSFILE"]=cfg["passfile"]
port=str(cfg["local_port"])
if cfg["transport"]=="ssh-local-forward":
    state=Path(cfg["state_root"]);state.mkdir(parents=True,exist_ok=True,mode=0o700)
    control=str(state/"node-b.sock")
    with (state/"tunnel.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        status=subprocess.run(["ssh","-S",control,"-O","check",cfg["ssh_host"]],capture_output=True,text=True,timeout=12)
        if status.returncode:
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
os.execve(command[0],command,env)
