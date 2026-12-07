#!/usr/bin/env python3
"""PO-Heron r1398: classify $HOME top-level entries for metabolism (Arthur 2026-11-22 13:02).
plan  -> print TSV: class<TAB>name<TAB>mtime<TAB>reason   (read-only)
apply <planfile> -> move every 'move' row into <WORK>/_to_delete/<node>-HOME/_to_delete/home-<date>/ (no delete; R131L194)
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
def plan():
    txt = refs_text(); procs = proc_paths(); rows = []; deep, complete = deep_refs()
    if not complete: print('WARN deep_refs time budget hit', file=sys.stderr)
    for n in sorted(os.listdir(H)):
        p = os.path.join(H, n)
        try: mt = os.lstat(p).st_mtime
        except Exception: continue
        age = (NOW - mt) / 86400; ds = time.strftime("%Y-%m-%d", time.localtime(mt))
        used = any(x == p or x.startswith(p + "/") for x in procs)
        inref = (n in deep) or (("~/" + n) in txt) or (p in txt) or (("$HOME/" + n) in txt)
        if odd(n): rows.append(("move", n, ds, "壞掉的檔名")); continue
        if used: rows.append(("keep", n, ds, "執行中程式在用")); continue
        if any(g.search(n) for g in GARBAGE): rows.append(("move", n, ds, "備份／暫存檔")); continue
        if re.match(r"^\.zsh_history_", n) and HOST.split(".")[0] not in n and n not in (".zsh_history_plusle", ".zsh_history_celebi", ".zsh_history_minun", ".zsh_history_nv960"):
            rows.append(("move", n, ds, "已退役主機的歷史")); continue
        if n in KEEP_NAMES: rows.append(("keep", n, ds, "常用")); continue
        if DB_LIKE.search(n): rows.append(("ask", n, ds, "資料庫資料，沒在跑" )); continue
        if inref: rows.append(("keep", n, ds, "設定檔有引用")); continue
        if age < 14: rows.append(("ask", n, ds, "兩週內有動")); continue
        rows.append(("move", n, ds, f"沒引用、{int(age)} 天沒動"))
    for r in rows: print("\t".join(r))
def apply(pf):
    dest = str(todelete.stage_of(H) / ("home-" + time.strftime("%Y%m%d"))); os.makedirs(dest, exist_ok=True); log = []
    for line in open(pf, encoding="utf-8", errors="surrogateescape"):
        c, n = line.rstrip("\n").split("\t")[:2]
        if c != "move": continue
        src = os.path.join(H, n); dst = os.path.join(dest, n if n.isprintable() and n not in ("\\",";","~") else "odd-" + n.encode("utf-8","surrogateescape").hex()[:16])
        if not os.path.lexists(src) or os.path.lexists(dst): log.append(("skip", n)); continue
        try: os.rename(src, dst)
        except OSError as e:
            if e.errno != errno.EXDEV: raise
            log.append(("skip-cross-device", n)); continue
        log.append(("moved", n))
    json.dump(log, open(os.path.join(dest, "MOVED.json"), "w"), ensure_ascii=True, indent=0)
    print(sum(1 for a, _ in log if a == "moved"), "moved ->", dest)
if __name__ == "__main__":
    plan() if sys.argv[1] == "plan" else apply(sys.argv[2])
