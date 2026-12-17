#!/usr/bin/env python3
"""PO-Heron r1398: classify $HOME top-level entries for metabolism (Arthur 2026-11-22 13:02).
plan  -> print TSV: class<TAB>name<TAB>mtime<TAB>reason<TAB>identity   (read-only)
apply <planfile> -> move every 'move' row into <WORK>/_to_delete/<node>-HOME/_to_delete/home-<date>-<run>/items/ (no delete; R131L194)
"""
import os, re, sys, time, glob, subprocess, json, errno
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import todelete_root as todelete  # noqa: E402  R131L194：_to_delete 只在 Work/ 下
sys.stdout.reconfigure(errors="surrogateescape")
H = os.path.expanduser("~"); HOST = os.uname().nodename
NOW = time.time()
KEEP_NAMES = {"Work", ".ssh", ".config", ".local", ".cache", ".bh", ".omp", ".codex", ".claude", ".claude.json",
  ".gitconfig", ".git-credentials", ".netrc", ".pgpass", ".secrets", ".npmrc", ".condarc", ".bashrc", ".bash_profile",
  ".bash_logout", ".profile", ".zshrc", ".zshenv", ".zprofile", ".zlogin", ".bashenv", ".zsh_history", ".bash_history",
  ".tmux.conf", ".tmux", ".antidote", ".zsh", ".zfunc", ".zsh_plugins.txt", ".zsh_plugins.zsh", ".zsh_plugins.pre.txt",
  ".zsh_plugins.pre.zsh", ".zcompdump", ".cloudflared", ".docker", ".gnupg", ".pki", ".aws", ".azure", ".kube",
  "Documents", "Downloads", "Personal", "School", "Archive", "arthur", "snap", ".venvs", "venvs", "miniconda3", ".conda",
  ".mamba", "micromamba", ".nv", ".triton", ".cursor-server", ".vscode-server", ".dbus", ".terminfo", ".local",
  "_to_delete", ".lesshst", ".python_history", ".wget-hsts", ".viminfo", ".vim", ".motd_shown", ".sudo_as_admin_successful",
  "datasets", "models", "research", "wandb", ".modelscope", ".lhotse", "Project", "Obsidian", "worktrees", "Worktrees"}
DB_LIKE = re.compile(r"(postgres|pgdata|pg17|pg-dump|\.r577pg17x)", re.I)
GARBAGE = [re.compile(p) for p in [r"\.bak", r"bh-bak", r"\.tmp\.", r"^\.claude\.json\.tmp", r"^\.crontab-before-",
  r"^\.zcompdump[.-]", r"^\.zshrc\.(bak|before|preimage|bh-)", r"^\.zshenv\.(bak|bh-)", r"^\.tmux\.conf\.bak",
  r"^\.viminf[oz]\.tmp$", r"^\.wtest-", r"^\.router_py_bak", r"^\.node-x-vs-node-c-probe", r"preimage", r"backup\.\d",
  r"^\.tmux-capture\.txt$", r"^\.inbox-sentinel\.log$", r"^\.k4-agent-state-backup\.py$", r"^\.finch-setup-agent-wb\.sh$"]]
def odd(n): return n in {"\\", ";", "~"} or any(ord(c) < 32 or c == "�" for c in n) or not n.isprintable()
def refs_text():
    t = []
    for f in [".zshrc", ".zshenv", ".bashrc", ".profile", ".bash_profile", ".zprofile", ".zlogin", ".bashenv", ".ssh/config", ".tmux.conf"]:
        try: t.append(open(os.path.join(H, f), errors="ignore").read())
        except Exception: pass
    for f in glob.glob(os.path.join(H, ".ssh/config.d/*")) + glob.glob(os.path.join(H, ".config/systemd/user/*")) + glob.glob(os.path.join(H, ".config/systemd/user/*/*")):
        try: t.append(open(f, errors="ignore").read())
        except Exception: pass
    try: t.append(subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout)
    except Exception: pass
    return "\n".join(t)
def proc_paths():
    s = set(); uid = os.getuid()
    for p in glob.glob("/proc/[0-9]*"):
        try:
            if os.stat(p).st_uid != uid: continue
            for l in ("cwd", "exe", "root"):
                try: s.add(os.readlink(f"{p}/{l}"))
                except Exception: pass
            s.update(a for a in open(f"{p}/cmdline", "rb").read().decode(errors="ignore").split("\0") if a.startswith("/") or a.startswith("~"))
            for fd in glob.glob(f"{p}/fd/*"):
                try: s.add(os.readlink(fd))
                except Exception: pass
        except Exception: pass
    return s

def deep_refs():
    pat = re.compile(r"(?:~|\$HOME|\$\{HOME\}|" + re.escape(H) + r")/([^/\s\x22\x27\x60:;,)\]]+)")
    names = set(); t0 = time.time()
    roots = [os.path.join(H, r) for r in ("Work/.bh/scripts", "Work/.bh/config", ".config", ".claude", ".codex", ".omp", ".local/bin", ".ssh")]
    skip = {"node_modules", ".git", "__pycache__", "venv", ".venv", "site-packages", "projects", "sessions", "logs", "file-history", "shell-snapshots", "todos", "statsig", "extensions", "CachedData"}
    for r in roots:
        for dp, dn, fn in os.walk(r):
            dn[:] = [d for d in dn if d not in skip]
            if time.time() - t0 > 90: return names, False
            for f in fn:
                fp = os.path.join(dp, f)
                try:
                    if os.path.getsize(fp) > 512000: continue
                    names.update(pat.findall(open(fp, errors="ignore").read()))
                except Exception: pass
    return names, True
import stat, tempfile, argparse
def identity(p):
    st = os.lstat(p)
    return ":".join(map(str, (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)))
def candidates():
    txt = refs_text(); procs = proc_paths(); rows = []; deep, complete = deep_refs()
    if not complete: print('WARN deep_refs time budget hit', file=sys.stderr)
    identities = {}
    for n in sorted(os.listdir(H)):
        p = os.path.join(H, n)
        try: identities[n] = identity(p); mt = os.lstat(p).st_mtime
        except Exception: continue
        age = (NOW - mt) / 86400; ds = time.strftime("%Y-%m-%d", time.localtime(mt))
        used = any(x == p or x.startswith(p + "/") for x in procs)
        inref = (n in deep) or (("~/" + n) in txt) or (p in txt) or (("$HOME/" + n) in txt)
        if odd(n): rows.append(("ask", n, ds, "特殊檔名，需人工核對")); continue
        if used or inref or n in KEEP_NAMES:
            rows.append(("keep", n, ds, "受保護、執行中或有引用")); continue
        if not complete or DB_LIKE.search(n) or not stat.S_ISREG(os.lstat(p).st_mode):
            rows.append(("ask", n, ds, "盤點未完成或需另驗的類型")); continue
        if age < 14: rows.append(("ask", n, ds, "兩週內有動")); continue
        rows.append(("move", n, ds, f"沒引用、{int(age)} 天沒動"))

    return [(*r, identities[r[1]]) for r in rows]

def plan():
    for cls, n, ds, reason, ident in candidates():
        print("\t".join((cls, ascii(n) if odd(n) else n, ds, reason, ident)))

def apply(pf):
    requested = {}
    with open(pf, encoding="utf-8", errors="surrogateescape") as fp:
        for line in fp:
            cols = line.rstrip("\n").split("\t")
            if cols[0] != "move": continue
            if len(cols) != 5: raise ValueError("refresh the plan before moving")
            _, n, _, _, ident = cols
            if not n or n in (".","..") or odd(n) or "/" in n or n in requested:
                raise ValueError("invalid or repeated HOME child")
            requested[n] = ident
    if not requested: return
    eligible = {n: i for c,n,_,_,i in candidates() if c == "move"}
    selected = {n:i for n,i in requested.items() if eligible.get(n) == i}
    if not selected:
        print("0 moved; no current eligible matches"); return
    root = todelete.stage_of(H)
    work = todelete.work_root()
    if not root.is_relative_to(work / "_to_delete") or root.resolve() != root:
        raise ValueError("unsafe stage")
    root.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix=time.strftime("home-%Y%m%d-"),dir=root))
    items = dest / "items"
    items.mkdir()
    def record(path, data):
        with path.open("x", encoding="utf8") as f:
            json.dump(data,f,ensure_ascii=True); f.flush(); os.fsync(f.fileno())
    record(dest/"INTENT.json",dict(home=H, items=selected))
    log = []
    with (dest/"events.jsonl").open("x",encoding="utf8") as events:
        for n,i in requested.items():
            src, dst = Path(H)/n, items/n
            status = "skip-changed-or-protected"
            if n in selected:
                try:
                    if identity(src) == i and not os.path.lexists(dst):
                        src.rename(dst); status = "moved"
                except FileNotFoundError: status = "skip-absent"
                except OSError as e:
                    if e.errno != errno.EXDEV: raise
                    status = "skip-cross-device"
            log.append((status,n))
            events.write(json.dumps(log[-1])+"\n"); events.flush(); os.fsync(events.fileno())
    record(dest/"MOVED.json",log)
    print(sum(1 for a, _ in log if a == "moved"), "moved ->", items)

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    cmd=parser.add_subparsers(dest="cmd",required=True)
    cmd.add_parser("plan")
    cmd.add_parser("apply").add_argument("planfile")
    args=parser.parse_args()
    if args.cmd=="plan": plan()
    else: apply(args.planfile)
