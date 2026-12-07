#!/usr/bin/env python3
"""一鍵註冊／一鍵註銷席位（Arthur 2026-11-21 16:13「現在立刻把School-Goose-1 跟-2獨立創出來 -1是原School-Goose -2做一個副本 改名即可
相關註冊處理好  並且以後要簡化成一鍵註冊一鍵註銷」）。PO-Heron r1355。

  seat.py register   <席位> --kind Agent|Goose|Heron --from <範本席位> [--dry]
  seat.py deregister <席位> [--dry]
  seat.py rename     <舊席位> <新席位> [--dry]          # 舊名的 persona、Plan、收件匣全部改成新名

register 一次做完：Harness 外層 PERSONAS/<kind>/<席位>/（照範本複製、改名）、WORKTIME/<席位>.json、REGISTRY/CURRENT-SEATS.json；
Thread 收件匣（根、read、History、Plan/ROUNDS，Plan/CURRENT.json 照範本、seat 改名）；Obsidian.BH:agent/<席位>/NOTES.md、PR.md；
node-b、node-c 的收件匣資料夾；最後跑 harness-mirror 存成新版。已存在的部分不覆蓋。
deregister：從 CURRENT-SEATS 移除；persona、WORKTIME 搬到 <Work>/_to_delete/<Harness 相對路徑>/_to_delete/seat-<席位>-<時間>/（R131L194）；收件匣整個搬到 .bh/Thread/_retired/；不刪任何檔。
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import todelete_root as todelete  # noqa: E402  R131L194：_to_delete 只在 Work/ 下
W = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
H = W / "Obsidian/BH/Harness"; T = W / ".bh/Thread"; AG = W / "Obsidian/BH/agent"
PEERS = {"node-b": "<WORK_ROOT>", "node-c": "<WORK_ROOT>"}
TS = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
LOG = []

def act(dry, what, fn=None):
    LOG.append(("DRY " if dry else "") + what)
    if not dry and fn: fn()

def seats():
    return json.loads((H / "REGISTRY/CURRENT-SEATS.json").read_text(encoding="utf-8"))

def kind_of(seat, reg=None):
    reg = reg or seats()
    for k in ("Agent", "Goose", "Heron", "Finch"):
        if seat in reg.get(k, []): return k
    for k in ("Agent", "Goose", "Heron", "Finch"):
        if (H / "PERSONAS" / k / seat).is_dir() or (T / k / seat).is_dir(): return k
    return None

def rename_text(text, old, new):
    return re.sub(r"(?<![A-Za-z0-9_-])" + re.escape(old) + r"(?![A-Za-z0-9_])(?!-\d)", new, text)

def copy_renamed(src, dst, old, new, dry):
    if dst.exists():
        LOG.append(f"keep {dst.relative_to(W)}（已存在）"); return
    def go():
        shutil.copytree(src, dst) if src.is_dir() else shutil.copy2(src, dst)
        for f in ([dst] if dst.is_file() else [p for p in dst.rglob("*") if p.is_file()]):
            if f.suffix in (".md", ".json", ".yaml", ".txt"):
                t = f.read_text(encoding="utf-8"); n = rename_text(t, old, new)
                if n != t: f.write_text(n, encoding="utf-8")
    act(dry, f"create {dst.relative_to(W)}（從 {src.relative_to(W)} 複製並把 {old} 改成 {new}）", go)

def registry_add(seat, kind, dry):
    reg = seats()
    if seat in reg.get(kind, []): LOG.append(f"keep CURRENT-SEATS {kind}:{seat}"); return
    def go():
        reg.setdefault(kind, []).append(seat)
        (H / "REGISTRY/CURRENT-SEATS.json").write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    act(dry, f"CURRENT-SEATS 加入 {kind}:{seat}", go)

def registry_remove(seat, dry):
    reg = seats(); hit = [k for k in ("Agent", "Goose", "Heron", "Finch") if seat in reg.get(k, [])]
    if not hit: LOG.append(f"CURRENT-SEATS 沒有 {seat}"); return
    def go():
        for k in hit: reg[k] = [s for s in reg[k] if s != seat]
        (H / "REGISTRY/CURRENT-SEATS.json").write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    act(dry, f"CURRENT-SEATS 移除 {seat}", go)

def inbox(seat, kind, template, dry):
    root = T / kind / seat
    for sub in ("", "read", "History", "Plan", "Plan/ROUNDS"):
        d = root / sub
        if not d.is_dir(): act(dry, f"mkdir {d.relative_to(W)}", lambda d=d: d.mkdir(parents=True, exist_ok=True))
    plan = root / "Plan/CURRENT.json"
    tp = (T / (kind_of(template) or kind) / template / "Plan/CURRENT.json") if template else None
    if not plan.exists():
        if tp and tp.exists():
            def go():
                d = json.loads(tp.read_text(encoding="utf-8")); d["seat"] = seat
                d["seat_registered"] = f"seat.py register {TS}（範本 {template}）"
                plan.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            act(dry, f"create {plan.relative_to(W)}（照 {template} 的 Plan，seat 改成 {seat}）", go)
        else:
            act(dry, f"create {plan.relative_to(W)}（空白 Plan）", lambda: plan.write_text(json.dumps({"schema": "bh/plan-current/v1", "seat": seat}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"))
    else:
        d = json.loads(plan.read_text(encoding="utf-8"))
        if d.get("seat") != seat:
            def fix():
                d["seat_previous"] = d.get("seat"); d["seat"] = seat
                plan.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            act(dry, f"Plan/CURRENT.json 的 seat {d.get('seat')} → {seat}", fix)
    for alias, base in PEERS.items():
        cmd = f"mkdir -p {base}/.bh/Thread/{kind}/{seat}/read {base}/.bh/Thread/{kind}/{seat}/History {base}/.bh/Thread/{kind}/{seat}/Plan/ROUNDS"
        act(dry, f"{alias}: mkdir 收件匣", lambda c=cmd, a=alias: subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", a, c], capture_output=True, timeout=30))

def notes(seat, dry):
    d = AG / seat
    files = {"NOTES.md": f"---\nseat: {seat}\nkind: notes\n---\n\n# {seat} 的筆記\n",
             "PR.md": f"---\nseat: {seat}\nkind: pr-ledger\n---\n\n# {seat} 的 P&R 帳\n\n規則（R131L125）：每則 return 的 p&r 每條同輪寫進這張表（新列或更新舊列）。狀態只有三種：`open`、`已交 <席位> <MID>`、`已解 <日期> <怎麼解的>`。\n\n| 編號 | 開立 | 問題 | 分類 | 證據 | 誰能解 | 狀態 | 最後更新 |\n|---|---|---|---|---|---|---|---|\n"}
    for name, text in files.items():
        f = d / name
        if not f.exists():
            act(dry, f"create {f.relative_to(W)}", lambda f=f, t=text: (f.parent.mkdir(parents=True, exist_ok=True), f.write_text(t, encoding="utf-8")))

def mirror(dry):
    act(dry, "harness-mirror：存成新版 revision", lambda: LOG.append(subprocess.run([sys.executable, str(W / ".bh/scripts/po/harness-mirror.py"), "--force"], capture_output=True, text=True).stdout.strip()))

def register(seat, kind, template, dry):
    tk = kind_of(template) if template else None
    if template and not tk: raise SystemExit(f"找不到範本席位 {template}")
    tpl_persona = H / "PERSONAS" / (tk or kind) / template if template else None
    if tpl_persona and tpl_persona.is_dir(): copy_renamed(tpl_persona, H / "PERSONAS" / kind / seat, template, seat, dry)
    elif not (H / "PERSONAS" / kind / seat).exists():
        act(dry, f"create PERSONAS/{kind}/{seat}/PERSONA.md（空白，請補職責）", lambda: ((H / "PERSONAS" / kind / seat).mkdir(parents=True), (H / "PERSONAS" / kind / seat / "PERSONA.md").write_text(f"# {seat}\n", encoding="utf-8")))
    if template and (H / "WORKTIME" / f"{template}.json").exists():
        copy_renamed(H / "WORKTIME" / f"{template}.json", H / "WORKTIME" / f"{seat}.json", template, seat, dry)
    registry_add(seat, kind, dry); inbox(seat, kind, template, dry); notes(seat, dry); mirror(dry)

def deregister(seat, dry):
    kind = kind_of(seat)
    if not kind: raise SystemExit(f"找不到席位 {seat}")
    registry_remove(seat, dry)
    dest = todelete.stage_of(H, W) / f"seat-{seat}-{TS}"
    for src in (H / "PERSONAS" / kind / seat, H / "WORKTIME" / f"{seat}.json"):
        if src.exists(): act(dry, f"move {src.relative_to(W)} → {dest}/", lambda s=src: (dest.mkdir(parents=True, exist_ok=True), shutil.move(str(s), dest / s.name)))
    box = T / kind / seat
    if box.exists():
        ret = T / "_retired" / f"{kind}-{seat}-{TS}"
        act(dry, f"move {box.relative_to(W)} → {ret.relative_to(W)}", lambda: (ret.parent.mkdir(parents=True, exist_ok=True), shutil.move(str(box), ret)))
    mirror(dry)

def rename(old, new, dry):
    kind = kind_of(old) or kind_of(new)
    if not kind: raise SystemExit(f"找不到 {old}")
    pold, pnew = H / "PERSONAS" / kind / old, H / "PERSONAS" / kind / new
    if pold.is_dir() and not pnew.exists():
        copy_renamed(pold, pnew, old, new, dry)
        dest = todelete.stage_of(H, W) / f"seat-{old}-{TS}"
        act(dry, f"move PERSONAS/{kind}/{old} → {dest}/", lambda: (dest.mkdir(parents=True, exist_ok=True), shutil.move(str(pold), dest / old)))
    bold, bnew = T / kind / old, T / kind / new
    if bold.is_dir():
        if bnew.is_dir():
            legacy = bnew / "History" / f"legacy-{old}-{TS}"
            act(dry, f"move {bold.relative_to(W)} 全部內容 → {legacy.relative_to(W)}（新名收件匣已存在，舊的收進歷史）", lambda: (legacy.parent.mkdir(parents=True, exist_ok=True), shutil.move(str(bold), legacy)))
        else:
            act(dry, f"move {bold.relative_to(W)} → {bnew.relative_to(W)}", lambda: shutil.move(str(bold), bnew))
    reg = seats()
    if old in reg.get(kind, []): registry_remove(old, dry)
    registry_add(new, kind, dry); inbox(new, kind, None, dry); notes(new, dry); mirror(dry)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register"); r.add_argument("seat"); r.add_argument("--kind", required=True, choices=("Agent", "Goose", "Heron", "Finch")); r.add_argument("--from", dest="template"); r.add_argument("--dry", action="store_true")
    d = sub.add_parser("deregister"); d.add_argument("seat"); d.add_argument("--dry", action="store_true")
    n = sub.add_parser("rename"); n.add_argument("old"); n.add_argument("new"); n.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.cmd == "register": register(a.seat, a.kind, a.template, a.dry)
    elif a.cmd == "deregister": deregister(a.seat, a.dry)
    else: rename(a.old, a.new, a.dry)
    print("\n".join(LOG))
