#!/usr/bin/env python3
"""Cold page: every LLM seat's worktime flow (head/tail), projected from Harness/WORKTIME.

Arthur 2026-11-22 19:56: 「cold 再加一項  worktime flow  一樣是全llm的  現在已有的就投影過來 沒有的就先開檔」
Writes Obsidian/Main/human/cold/WorktimeFlow.md; creates an empty LOCAL WORKTIME/<seat>.json for seats without one.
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

def _t(p):
    try: return time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime))
    except OSError: return ""

def main(dry=False):
    panel = _mod("panel", WORK / ".bh/scripts/po/panel.py")
    pb = _mod("panel_board", WORK / ".bh/scripts/po/panel-board.py")
    st = json.load(open(WORK / ".bh/Thread/Heron/PO-Heron/Plan/thread-stall.json", encoding="utf-8"))
    dis = set((st.get("disable") or {}).keys())
    rows, created, detail = [], [], []
    for kind, seat in pb.seats():
        local = FLOW / f"{seat}.json"
        if not local.exists():
            created.append(seat)
            if not dry:
                local.write_text(json.dumps({"schema": "bh/worktime-flow/v1", "seat": seat, "extends": "DEFAULT",
                    "owner": seat, "commander": "PO-Heron",
                    "source": "PO-Heron r1412 開檔（Arthur 2026-11-22 19:56「沒有的就先開檔」）；目前不加步驟",
                    "head_add": [], "tail_add": [], "disable": []}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        try:
            p = panel.compile_panel(seat); items = p["items"]
        except Exception as e:
            items = []; p = {"layers": {}}
        head = [i for i in items if i.get("phase") == "head"]; tail = [i for i in items if i.get("phase") == "tail"]
        manual = [i for i in items if i.get("manual")]
        local_n = sum(1 for i in items if i.get("layer") == "LOCAL")
        h_at, age = "", None
        pg = WORK / "Obsidian/BH/human/Panels" / f"{seat}.md"
        try:
            import re as _re
            m = _re.search(r"更新：(\S+?)（", pg.read_text(encoding="utf-8")[:400])
            if "從沒跑過 panel" in pg.read_text(encoding="utf-8")[:600]:
                m = None
            if m:
                from datetime import datetime as _dt
                t = _dt.fromisoformat(m.group(1)); h_at = t.strftime("%m-%d %H:%M"); age = (time.time() - t.timestamp()) / 3600
        except OSError:
            pass
        if seat in dis: status = "停用"
        elif age is None: status = "從沒跑過 panel"
        elif age <= 24: status = "24 小時內有跑"
        else: status = f"{int(age // 24)} 天沒跑"
        rows.append((kind, seat, status, len(head), len(tail), len(manual), local_n, h_at, "新開" if seat in created else "有"))
        detail.append((kind, seat, head, tail))
    now = time.strftime("%Y-%m-%d %H:%M")
    L = ["# Worktime flow（全 LLM）", "", f"更新：{now}（node-a 每分鐘 panel 更新時一起重算；只讀。改流程：編 `OB:BH/Harness/WORKTIME/<席位>.json`，三層＝DEFAULT → CLUSTER-<類別> → 席位）", "",
         "| 類別 | 席位 | 實作狀況 | head 步數 | tail 步數 | 需手動 | 本席加的 | 最後跑 panel | 席位檔 |", "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| {} | [[panels/{}\\|{}]] | {} | {} | {} | {} | {} | {} | {} |".format(r[0], r[1], r[1], *r[2:]))
    L += ["", "「最後跑 panel」取自席位自己的 panel 頁（OB:BH/human/Panels/<席位>.md），只有該席跑 head／tail 時才會更新。", "", "## 各席流程"]
    for kind, seat, head, tail in detail:
        L += ["", f"> [!note]- {seat}（{kind}）", "> **head**"]
        L += [f"> - `{i.get('id')}`［{i.get('layer')}］{(i.get('desc') or i.get('manual') or '')[:80]}" for i in head] or ["> - （無）"]
        L += [">", "> **tail**"]
        L += [f"> - `{i.get('id')}`［{i.get('layer')}］{(i.get('desc') or i.get('manual') or '')[:80]}" for i in tail] or ["> - （無）"]
    if not dry:
        OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(json.dumps({"seats": len(rows), "created": created, "out": str(OUT)}, ensure_ascii=False))
    for r in rows: print("ROW", *r)

if __name__ == "__main__":
    main(dry="--dry" in sys.argv)
