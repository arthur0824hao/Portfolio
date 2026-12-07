#!/usr/bin/env python3
"""Harness 三台一致的自動守門（Arthur 2026-11-21 23:31「同步啊那些的 該自動化就自動化 別浪費token」）。

每次執行（node-a 上，systemd user timer 每 10 分鐘）：
 1. 本機 current revision 裡若有 Syncthing 暫存檔 `.syncthing.*.tmp`，保留路徑移到 <Work>/_to_delete/<Harness 相對路徑>/_to_delete/syncthing-tmp-auto/<時間>/（R131L194；在 Harness 外，不會被同步），再驗一次。
 2. 經既有 ssh master 讀 node-b、node-c 的 current.json 與 verify；落後或驗不過，就把 node-a 的 Harness 外層＋current 這一版 revision 直接推過去，再驗。
 3. 一行 JSON 記到 <WORK_ROOT>/.bh/state/harness-guard.jsonl；有動作或失敗才多寫細節。
只讀寫 Harness，不改 Syncthing 設定、不刪任何檔。
    python3 harness-guard.py [--dry-run]
"""
import fcntl, json, os, shutil, socket, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import todelete_root as todelete  # noqa: E402  R131L194：_to_delete 只在 Work/ 下

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
H = WORK / "Obsidian/BH/Harness"
LOG = WORK / ".bh/state/harness-guard.jsonl"
# PO-Heron r1388（11-22 09:0x）：R131L124 只准走 Tailscale／既有單一 ssh master。原本的 ssh 別名 node-b／node-c 會連到實驗室公開位址（<IP>），
# 改用 Tailscale 別名 node-b；node-c 從 node-a 沒有 Tailscale 路由，改只靠 Syncthing（bh-harness 資料夾）收 Harness，guard 不再連 node-c。
PEERS = {"node-b": "<WORK_ROOT>"}
EXCLUDE = ["./revisions", "./_to_delete", "./.selected-cache", "./_mirror-conflict", ".syncthing*", "*.sync-conflict-*", "__pycache__", ".git"]


def verify_local(rev):
    sys.path.insert(0, str(WORK / ".bh/scripts/lib"))
    import harness_selected_cache as hc
    try:
        hc.verify_selection((H / "revisions" / rev).resolve(), rev)
        return True
    except Exception:
        return False


def peer_state(host, work):
    code = ("import json,sys;sys.path.insert(0,'.bh/scripts/lib');import harness_selected_cache as h\n"
            "from pathlib import Path\nr=Path('Obsidian/BH/Harness').resolve();v=json.load(open(r/'current.json'))['revision']\n"
            "try:\n h.verify_selection(r/'revisions'/v,v);ok=True\nexcept Exception:\n ok=False\nprint(json.dumps({'rev':v,'ok':ok}))")
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", host, f"cd {work} && python3 -"], input=code, capture_output=True, text=True, timeout=60)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except Exception:
        return {"error": (p.stderr or p.stdout)[-200:]}


def push(host, work, rev):
    args = ["tar", "cf", "-", "-C", str(H)] + [f"--exclude={e}" for e in EXCLUDE] + [".", f"revisions/{rev}"]
    tar = subprocess.Popen(args, stdout=subprocess.PIPE)
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", host, f"cd {work}/Obsidian/BH/Harness && tar xf -"], stdin=tar.stdout, capture_output=True, text=True, timeout=900)
    tar.wait(timeout=60)
    return p.returncode == 0 and tar.returncode == 0, (p.stderr or "")[-200:]


def main():
    dry = "--dry-run" in sys.argv
    if socket.gethostname().split(".")[0].lower() != "node-a" and os.environ.get("BH_NODE") != "node-a":
        print("HARNESS_GUARD SKIP：只在 node-a 跑"); return 0
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if "--force" not in sys.argv and not dry and LOG.exists() and time.time() - LOG.stat().st_mtime < 600:
        print("HARNESS_GUARD SKIP：10 分鐘內剛跑過"); return 0
    lock = open(WORK / ".bh/state/harness-guard.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("HARNESS_GUARD SKIP：上一輪還在跑"); return 0
    rev = json.loads((H / "current.json").read_text(encoding="utf-8"))["revision"]
    rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rev": rev[:12], "tmp_moved": 0, "peers": {}}
    R = H / "revisions" / rev
    tmps = [p for p in R.rglob(".syncthing.*.tmp")]
    if tmps and not dry:
        dest = todelete.stage_of(H, WORK) / "syncthing-tmp-auto" / time.strftime("%Y%m%dT%H%M%S")
        for p in tmps:
            d = dest / p.relative_to(R); d.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(p), d)
    rec["tmp_moved"] = len(tmps)
    rec["local_ok"] = verify_local(rev)
    for host, work in PEERS.items():
        st = peer_state(host, work)
        row = {"before": st.get("rev", "")[:12], "ok": st.get("ok"), "error": st.get("error")}
        if not st.get("error") and (st.get("rev") != rev or not st.get("ok")) and rec["local_ok"] and not dry:
            ok, err = push(host, work, rev)
            after = peer_state(host, work)
            row.update(pushed=ok, push_err=err if not ok else None, after=after.get("rev", "")[:12], after_ok=after.get("ok"))
        rec["peers"][host] = row
    # target tree 檔也推到各台（Owl 11-21 23:3x cry：node-b 上讀到舊格式，派到 husk 的節點看不到）。
    trees = sorted(str(p.relative_to(WORK)) for p in WORK.glob(".bh/Thread/Heron/*/Plan/TARGET-TREE-*.md"))
    if trees and not dry:
        for host, work in PEERS.items():
            tar = subprocess.Popen(["tar", "cf", "-", "-C", str(WORK)] + trees, stdout=subprocess.PIPE)
            p = subprocess.run(["ssh", "-o", "BatchMode=yes", host, f"cd {work} && tar xf -"], stdin=tar.stdout, capture_output=True, text=True, timeout=60)
            tar.wait(timeout=30)
            rec["peers"].setdefault(host, {})["trees"] = len(trees) if p.returncode == 0 else ("FAIL " + (p.stderr or "")[-120:])
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("HARNESS_GUARD", json.dumps(rec, ensure_ascii=False))
    return 0 if rec["local_ok"] and all(r.get("after_ok", r.get("ok")) for r in rec["peers"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
