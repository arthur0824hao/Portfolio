#!/usr/bin/env python3
"""session-cap — Harness R131L146 第二層：session 檔超過上限，閒下來時同格換新 session。

PO-Heron r1432（2026-11-23；Arthur 02:04「每次到達threshold 就直接把她的歷史清空」、02:08 選 A 兩層都做）。
TARGET-TREE-session-cap S3。第一例是 Raven（780 MB，02:45 由 Raven 自己的守衛換成新檔）。

  python3 session-cap.py [--herdr-session dev_arthur] [--cap-mb 100]            # 只列出，不動任何席位
  python3 session-cap.py --herdr-session dev_arthur --apply --seat Raven       # 對一席執行換檔

流程（--apply）：確認該席 idle／done → 送「寫 Plan，寫完回 PLAN-SAVED」→ 等 idle／done → 送 /new
→ 等 idle／done → 讀回 agent_session 換了、新檔 < 1 MB → 送第一句「你是 <席>，讀你的 Plan 和收件匣，接著做」。
任何一步不符就停在原地（REFUSED），不殺程序、不重送。收據寫 .bh/state/session-cap/<席>-<時間>.json。
herdr 呼叫全部重用 self-compact-when-idle.py 的函式（agent_list／resolve_target／wait_for／send_prompt）。
"""
import argparse, importlib.util, json, os, subprocess, sys, time
from datetime import datetime
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
_spec = importlib.util.spec_from_file_location("sciw", WORK / ".bh/scripts/self-compact-when-idle.py")
sciw = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(sciw)
REST = ("idle", "done")
STATE = WORK / ".bh/state/session-cap"


_ORIG_RUN = sciw._run


def use_session(name):
    """herdr 的 server 用具名 session 時（node-a＝dev_arthur），在每個呼叫補 --session。"""
    if not name:
        return
    orig = _ORIG_RUN
    def _run(argv, timeout_s):
        return orig([argv[0], "--session", name] + list(argv[1:]), timeout_s)
    sciw._run = _run


def husk_pane(seat):
    """席位 → (herdr pane, herdr session)，用 launcher 綁定（bh husk read），不靠 pane 標題。
    PO-Heron r1433：omp 會把標題改成當下任務名（Raven 02:5x 是「LAUNCH: 核動 launcher 綁定…」），標題比對會找不到。"""
    try:
        out = subprocess.run(["bh", "husk", "read", seat, "--local-only", "--plain"], capture_output=True,
                             text=True, timeout=90).stdout
        d = json.loads(out)
    except Exception as exc:
        raise sciw.Refused("husk-read-failed", str(exc)[:200])
    if d.get("state") != "KNOWN" or not str(d.get("pane") or "").startswith("herdr:"):
        raise sciw.Refused("binding-not-known", f"state={d.get('state')} pane={d.get('pane')}")
    return d["pane"][len("herdr:"):], d.get("herdr_session") or ""


def size_of(agent):
    p = ((agent.get("agent_session") or {}).get("value")) or ""
    try:
        return p, os.path.getsize(p)
    except OSError:
        return p, None


def scan(cap):
    rows = []
    for a in sciw.agent_list():
        p, n = size_of(a)
        rows.append({"pane": a.get("pane_id"), "title": a.get("terminal_title_stripped") or a.get("terminal_title"),
                     "status": a.get("agent_status"), "agent": a.get("agent"), "session": p, "bytes": n,
                     "over_cap": bool(n and n > cap)})
    return rows


ARCHIVE_ROOTS = ["~/.omp/agent/sessions", "~/.pi/agent/sessions", "~/.codex/sessions", "~/.claude/projects"]


def archive_candidates(cap, min_age_h=24):
    """S4：>cap、min_age_h 小時沒改、不是任何 herdr agent 目前 agent_session 的 .jsonl。只列，不動。"""
    try:
        active = {os.path.realpath(((a.get("agent_session") or {}).get("value")) or "") for a in sciw.agent_list()}
    except sciw.Refused:
        active = None  # 看不到 herdr 就不判斷「沒在用」，全部標 unknown，不給候選
    now = time.time(); rows = []
    for root in ARCHIVE_ROOTS:
        base = Path(os.path.expanduser(root))
        if not base.is_dir():
            continue
        for f in base.rglob("*.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size <= cap:
                continue
            age_h = (now - st.st_mtime) / 3600
            in_use = None if active is None else os.path.realpath(f) in active
            comp = f.with_suffix("")  # 同名附件資料夾（omp：<session>/），常比 jsonl 還大，要一起收
            comp_bytes = sum(x.stat().st_size for x in comp.rglob("*") if x.is_file()) if comp.is_dir() else 0
            rows.append({"path": str(f), "bytes": st.st_size, "companion_dir": str(comp) if comp.is_dir() else None,
                         "companion_bytes": comp_bytes, "age_h": round(age_h, 1), "in_use": in_use,
                         "candidate": bool(active is not None and not in_use and age_h >= min_age_h)})
    return sorted(rows, key=lambda r: -r["bytes"])


def rotate(seat, cap, wait_ms):
    steps = []
    def step(name, **kw):
        steps.append(dict(step=name, at=datetime.now().astimezone().isoformat(timespec="seconds"), **kw))
    target, hs = husk_pane(seat)
    if hs:
        use_session(hs)
    agents = sciw.agent_list()
    old = next((a for a in agents if a.get("pane_id") == target), None)
    if old is None:
        raise sciw.Refused("bound-pane-not-in-herdr", f"pane={target}")
    status = old.get("agent_status") or "unknown"
    old_path, old_bytes = size_of(old)
    step("observe", target=target, status=status, session=old_path, bytes=old_bytes)
    if not old_bytes or old_bytes <= cap:
        raise sciw.Refused("under-cap", f"bytes={old_bytes} cap={cap}")
    if status not in REST:
        raise sciw.Refused("seat-busy", f"status={status}")
    sciw.send_prompt(target, "session-cap（Harness R131L146）：你的 session 檔超過上限，等一下會換新檔。"
                     "先把手上的事寫進你的 Plan，寫完只回一行 PLAN-SAVED。")
    step("sent-plan-save")
    ok, got = sciw.wait_for(target, REST, wait_ms)
    step("plan-save-rest", ok=ok, state=got)
    if not ok:
        raise sciw.Refused("plan-save-timeout", "seat never came back to rest")
    sciw.send_prompt(target, "/new")
    step("sent-new")
    time.sleep(3)
    ok, got = sciw.wait_for(target, REST, wait_ms)
    step("new-rest", ok=ok, state=got)
    now = next((a for a in sciw.agent_list() if a.get("pane_id") == target), None)
    new_path, new_bytes = size_of(now or {})
    step("readback", session=new_path, bytes=new_bytes)
    if not now or new_path == old_path:
        raise sciw.Refused("session-not-rotated", f"session still {new_path}")
    if new_bytes is not None and new_bytes >= 1_000_000:
        raise sciw.Refused("new-session-too-big", f"bytes={new_bytes}")
    sciw.send_prompt(target, f"你是 {seat}。讀你的 Plan 和收件匣，接著做。舊 session 已換掉（R131L146），不要接續舊的。")
    step("sent-first-line")
    return {"state": "ROTATED", "seat": seat, "pane": target, "old": old_path, "old_bytes": old_bytes,
            "new": new_path, "steps": steps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--herdr-session", default=os.environ.get("BH_HERDR_SESSION", ""))
    ap.add_argument("--cap-mb", type=float, default=100)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--seat")
    ap.add_argument("--wait-ms", type=int, default=600000)
    ap.add_argument("--archive", action="store_true", help="S4：列出可歸檔的舊 session（只列，不動）")
    ap.add_argument("--min-age-h", type=float, default=24)
    a = ap.parse_args()
    use_session(a.herdr_session)
    cap = int(a.cap_mb * 1_000_000)
    if a.archive:
        rows = archive_candidates(cap, a.min_age_h)
        print(json.dumps({"state": "ARCHIVE_DRY_RUN", "cap_bytes": cap, "min_age_h": a.min_age_h,
                          "candidates": sum(r["candidate"] for r in rows), "rows": rows}, ensure_ascii=False, indent=1))
        return 0
    if not a.apply:
        print(json.dumps({"state": "DRY_RUN", "cap_bytes": cap, "agents": scan(cap)}, ensure_ascii=False, indent=1))
        return 0
    if not a.seat:
        ap.error("--apply 要指定 --seat")
    try:
        doc = rotate(a.seat, cap, a.wait_ms)
    except sciw.Refused as e:
        doc = {"state": "REFUSED", "seat": a.seat, "code": e.code, "detail": getattr(e, "detail", "")}
    STATE.mkdir(parents=True, exist_ok=True)
    out = STATE / f"{a.seat}-{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(doc, ensure_ascii=False), "\nRECEIPT", out)
    return 0 if doc["state"] == "ROTATED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
