#!/usr/bin/env python3
"""Cold page: every LLM seat's worktime flow (head/tail), projected from Harness/WORKTIME.

Arthur 2026-11-22 19:56: 「cold 再加一項  worktime flow  一樣是全llm的  現在已有的就投影過來 沒有的就先開檔」
Writes Obsidian/Main/human/cold/WorktimeFlow.md; read-only with respect to Harness and seat state.
"""
import importlib.util, json, os, sys, time
from pathlib import Path
WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
FLOW = WORK / "Obsidian/BH/Harness/WORKTIME"
OUT = WORK / "Obsidian/Main/human/cold/WorktimeFlow.md"
STATE = Path.home() / ".local/state/bh/panel"

def _mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec)
    old = sys.argv; sys.argv = [str(path)]
    try: spec.loader.exec_module(m)
    finally: sys.argv = old
    return m

def flow_status(row):
    from datetime import datetime
    state = row.get("status")
    try:
        when = datetime.fromisoformat(row.get("head_at") or "")
        stamp = when.astimezone().strftime("%m-%d %H:%M") if when.tzinfo else "待核"
    except (ValueError, TypeError):
        stamp = "待核"
    if state == "停用":
        return state, stamp
    if stamp == "待核":
        return "缺開工讀數", stamp
    return {"已放行": "已放行", "head 之後還沒放行": "未見同輪放行"}.get(state, "待核"), stamp


def main(dry=False, snapshot=None):
    panel = _mod("panel", WORK / ".bh/scripts/po/panel.py")
    if snapshot is None:
        snapshot = _mod("overview", WORK / ".bh/scripts/po/cold-panel.py").seat_pages()
    if not snapshot:
        raise RuntimeError("EMPTY_PANEL_SNAPSHOT")
    rows, missing, detail = [], [], []
    for row in snapshot:
        kind, seat = row["kind"], row["seat"]
        local = FLOW / f"{seat}.json"
        if not local.is_file():
            missing.append(seat)
        compiled = True
        try:
            p = panel.compile_panel(seat); items = p["items"]
        except Exception:
            compiled = False
            items = []
        head = [i for i in items if i.get("phase") == "head"]; tail = [i for i in items if i.get("phase") == "tail"]
        manual = [i for i in items if i.get("manual")]
        local_n = sum(1 for i in items if i.get("layer") == "LOCAL")
        status, h_at = flow_status(row)
        counts = (len(head), len(tail), len(manual), local_n) if compiled else ("待核",) * 4
        rows.append((kind, seat, status, *counts, h_at, "缺席位檔" if seat in missing else "有"))
        detail.append((kind, seat, head, tail))
    now = time.strftime("%Y-%m-%d %H:%M")
    L = ["# Worktime flow（全 LLM）", "", f"更新：{now}（跟 [[Panel]] 同次更新。流程由 DEFAULT、類別和席位設定合成）", "",
         "| 類別 | 席位 | 正式流程 | head 步數 | tail 步數 | 需手動 | 本席加的 | 最近開工 | 席位檔 |", "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| {} | [[panels/{}\\|{}]] | {} | {} | {} | {} | {} | {} | {} |".format(r[0], r[1], r[1], *r[2:]))
    L += ["", "「最近開工」和「正式流程」與總覽使用同一次讀數。開工可以跨多輪對話。點席位看最新交接與下一步，未見放行不代表停工。", "", "## 各席流程"]
    for kind, seat, head, tail in detail:
        L += ["", f"> [!note]- {seat}（{kind}）", "> **head**"]
        L += [f"> - `{i.get('id')}`［{i.get('layer')}］{(i.get('desc') or i.get('manual') or '')[:80]}" for i in head] or ["> - （無）"]
        L += [">", "> **tail**"]
        L += [f"> - `{i.get('id')}`［{i.get('layer')}］{(i.get('desc') or i.get('manual') or '')[:80]}" for i in tail] or ["> - （無）"]
    if not dry:
        tmp = OUT.with_name(f".{OUT.name}.{os.getpid()}.tmp")
        tmp.write_text("\n".join(L) + "\n", encoding="utf-8")
        os.replace(tmp, OUT)
    print(json.dumps({"seats": len(rows), "created": [], "missing": missing, "out": str(OUT)}, ensure_ascii=False))
    for r in rows: print("ROW", *r)

if __name__ == "__main__":
    main(dry="--dry" in sys.argv, snapshot=json.load(sys.stdin) if "--snapshot" in sys.argv else None)
