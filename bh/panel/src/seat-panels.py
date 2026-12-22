#!/usr/bin/env python3
"""每席的唯讀 panel（Arthur 2026-11-22 15:04「panel 分成編輯與 read，正常使用都是只讀，一切不需要 LLM 操作，
自動化把所需資訊直接整理好擺到我／LLM 面前；所需資訊＝共用資訊＋自己基礎資訊＋自己設定的自己想看的資訊」）。

read（本程式自動產生，不要手改）：Obsidian.Main:human/cold/panels/<席>.md
edit（想看什麼）：Harness WORKTIME 的 "view" 鍵，分三層疊起來，跟 head／tail 一樣：
  DEFAULT.json（全部席位共用）→ CLUSTER-<類>.json（同類共用）→ <席>.json（自己）
  view 項目：{"title": "...", "file": "OB:<vault>/<路徑>" 或 "Work:<路徑>", "lines": 15}
            {"title": "...", "cards": ["BH-56", ...]}
            {"use": "<範本名>"} → 引用 WORKTIME/views/<範本名>.json 的 view 清單（可復用）
    python3 seat-panels.py [--seat X]
"""
import argparse, glob, json, os, re, sys, time
from datetime import datetime
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
sys.path.insert(0, str(WORK / ".bh/scripts/po"))
OB = WORK / "Obsidian"
OUT = OB / "Main/human/cold/panels"
WT = OB / "BH/Harness/WORKTIME"


def esc(s):
    return str(s if s is not None else "").replace("|", "／").replace("\n", " ").replace("[[", "［［").replace("]]", "］］")


def fm(path):
    try:
        t = path.read_text(encoding="utf-8")
    except Exception:
        return {}
    if not t.startswith("---\n"):
        return {}
    d = {}
    for line in t[4:t.find("\n---", 4)].splitlines():
        m = re.match(r"([^:#\s][^:]*):\s*(.*)$", line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip().strip("\x22\x27")
    return d


def ago(ts):
    if not ts:
        return "—"
    s = time.time() - ts
    return f"{int(s // 60)} 分前" if s < 3600 else (f"{s / 3600:.1f} 小時前" if s < 86400 else f"{s / 86400:.1f} 天前")


def last_read(kind, seat):
    best = 0
    for p in (WORK / ".bh/Thread" / kind / seat / "read").glob("*"):
        try:
            best = max(best, p.stat().st_mtime)
        except OSError:
            pass
    return best


def tracker_circuit(seat):
    """Read Main's live loops without promoting late edits to older rounds."""
    try:
        lines = (OB / "Main/human/cold/tracker/circuits.md").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    groups, header = {}, None
    for line in lines:
        if not line.startswith("|"):
            continue
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if cells[0] == "circuit_id":
            header = cells
        elif header and len(cells) == len(header):
            row = dict(zip(header, cells))
            if row.get("Owner") and cells[0] and not cells[0].startswith("---"):
                groups.setdefault(cells[0], []).append(row)

    active = []
    for key, rows in groups.items():
        def order(r):
            try:
                stamp = datetime.fromisoformat(r.get("更新") or r.get("_edited") or "").timestamp()
            except (ValueError, OverflowError, OSError):
                stamp = 0
            return stamp, r.get("狀態") not in closed, number(r)
        def number(r):
            val = r.get("loop", "")
            return int(val) if val.isdecimal() else 0
        closed = {"完成", "暫停", "已封存", "停用"}
        latest = max(rows, key=order)
        if latest["Owner"] != seat:
            continue
        cohort = [r for r in rows if r["Owner"] == seat]
        if all(number(r) for r in cohort):
            latest = max(cohort, key=lambda r: (number(r), order(r)))
        for r in cohort:
            if (r.get("loop") != latest.get("loop") or not r.get("狀態")
                    or r["狀態"] in closed or not r.get("目前階段")):
                continue
            phase = r["目前階段"].split("｜")[0][:42]
            label = " · ".join(filter(None, [key, "第" + r["loop"] + "輪" if r.get("loop") else "",
                                           phase, r["狀態"]]))
            if label not in active:
                active.append(label)
    return "、".join(active) or None


def circuit(kind, seat):
    try:
        d = json.loads((WORK / ".bh/Thread" / kind / seat / "Plan/CURRENT.json").read_text(encoding="utf-8"))
        c = d.get("circuit")
        if isinstance(c, dict):
            c = " · ".join(str(c[k]) for k in ("id", "display_name", "phase") if c.get(k)) or None
        return c, d.get("updated_at") or d.get("generated_at"), d.get("next_trigger")
    except Exception:
        return None, None, None


def pr_rows(seat):
    p = OB / "BH/agent" / seat / "PR.md"
    rows, header = [], None
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except Exception:
        return rows
    for line in lines:
        if not line.startswith("|"):
            continue
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if c and c[0] == "編號":
            header = c
        elif header and len(c) >= len(header) and re.match(r".*PR-", c[0]):
            r = dict(zip(header, c))
            st = r.get("狀態", "")
            if not re.match(r"(done|closed|完成|關)", st):
                rows.append(r)
    return rows


def view_items(kind, seat, seen=None):
    seen = seen or set()
    items = []
    for f in ("DEFAULT.json", f"CLUSTER-{kind}.json", f"{seat}.json"):
        try:
            items += json.loads((WT / f).read_text(encoding="utf-8")).get("view", [])
        except Exception:
            pass
    out = []
    def expand(lst):
        for it in lst:
            u = it.get("use")
            if u and u not in seen:
                seen.add(u)
                try:
                    expand(json.loads((WT / "views" / f"{u}.json").read_text(encoding="utf-8")).get("view", []))
                except Exception:
                    out.append({"title": f"範本 {u} 讀不到"})
            elif not u:
                out.append(it)
    expand(items)
    return out


def resolve(ref):
    if ref.startswith("OB:"):
        return OB / ref[3:]
    if ref.startswith("Work:"):
        return WORK / ref[5:]
    return OB / ref


def card_line(cid):
    for p in glob.glob(str(OB / "Main/scrumban/cards" / f"{cid}*.md")) + glob.glob(str(OB / "Main/human/*" / f"*{cid}*.md")):
        d = fm(Path(p))
        return f"| {esc(cid)} | {esc(d.get(chr(24037) + chr(20316) + chr(21253)) or Path(p).stem)} | {esc(d.get(chr(27396)))} |"
    return f"| {esc(cid)} | 找不到這張卡 | — |"


def shared_block(trees, stalls):
    L = ["## 共用", ""]
    try:
        pa = json.loads((WORK / ".bh/state/panel-arthur.json").read_text(encoding="utf-8"))
        ln = pa.get("lanes", {})
        L.append(f"- Arthur 的卡：Ready {ln.get('Ready', 0)}、Active {ln.get('Active', 0)}、Processed {ln.get('Processed', 0)}、I&A {ln.get('Issue&&Agenda', 0)}")
    except Exception:
        pass
    try:
        rev = json.loads((OB / "BH/Harness/current.json").read_text(encoding="utf-8"))["revision"][:12]
        L.append(f"- Harness：{rev}")
    except Exception:
        pass
    try:
        with (WORK / ".bh/state/harness-guard.jsonl").open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 65536))
            g = json.loads(f.read().strip().splitlines()[-1])
        peers = g.get("peers") or {}
        if peers:
            L.append("- 上次同步檢查 " + str(g.get("at", "時間未知")) + "（非即時）：" +
                     "、".join(f"{esc(k)} {'通過' if v.get('ok') is True else '未確認'}" for k,v in peers.items()))
    except Exception:
        pass
    if stalls:
        L.append("- read/ 最近檔案時間超過 6 小時的席位：" + "、".join(stalls))
    return L + [""]


def view_block(kind, seat):
    L = []
    items = view_items(kind, seat)
    L += ["## 我想看的", ""]
    if not items:
        L += ["（尚未指定額外資料，可在個人工作台增減觀測項目。）", ""]
    for it in items:
        L.append(f"### {esc(it.get('title') or it.get('file') or '項目')}")
        L.append("")
        if it.get("file"):
            p = resolve(it["file"])
            try:
                txt = p.read_text(encoding="utf-8").splitlines()[: int(it.get("lines", 15))]
                L += ["```text"] + [x.replace("```", "ˋˋˋ") for x in txt] + ["```"]
            except Exception:
                L.append(f"讀不到 {esc(it['file'])}")
        if it.get("cards"):
            L += ["| 卡 | 工作包 | 欄 |", "|---|---|---|"] + [card_line(c) for c in it["cards"]]
        L.append("")
    return L


def render(kind, seat, trees, stalls, now, old):
    lr = old["read_time"] if "read_time" in old else last_read(kind, seat)
    cir, cir_at, nxt = circuit(kind, seat)
    live = tracker_circuit(seat) if kind == "Goose" else None
    if live:
        cir, cir_at = live + "（Main 流程表）", None
    L = ["---", f"seat: {seat}", f"kind: {kind}", "view: read", "generated_by: .bh/scripts/po/seat-panels.py", f"updated: {now}", "---", "",
         f"# {seat}", "", f"更新：{now[:16].replace('T', ' ')}　這頁自動產生、只讀；要改想看的東西，改 Harness WORKTIME 的 view（見最下面）。", ""]
    L += [f"[[human/cold/席位工作台/{seat}|開啟可自行編排的工作台]]", ""]
    L += shared_block(trees, stalls)
    L += ["## 基礎", "",
          f"- 狀態：{esc(old.get('status') or '—')}；最近 head：{esc((old.get('head_at') or '—')[:16])}",
          f"- 收件匣：{old['inbox'] if old['inbox'] is not None else '待核'} 封 Thread、{old['returns'] if old['returns'] is not None else '待核'} 件機器回件與通知（machine/ 與根目錄待分流）、{old['doctor'] if old['doctor'] is not None else '待核'} 個 Doctor 通知、{old['review'] if old['review'] is not None else '待核'} 個待核檔；read/ 最近檔案時間：{ago(lr)}",
          f"- circuit：{esc(cir or '—')}" + (f"（Plan 更新 {esc(str(cir_at)[:16])}）" if cir_at else ""),
          ""]
    if old.get("notice_topics"):
        names = {"wag-binding-fault": "終端綁定異常", "bh-engine-notice": "排程通知", "mobile-vault-conflicts": "手機同步衝突"}
        L += ["- 收件主題（按檔名分組，逐封保留）：" + "、".join(f"{names[t]} {n} 封" for t,n in sorted(old["notice_topics"].items())), ""]
    own = [t for t in trees if t.get("owner") == seat]
    mine = [(t, n) for t in trees for n in t["nodes"] if n.get("who") == seat and n.get("group") not in (None, "done")]
    if own:
        L += ["### 自己負責的 target tree", "", "| 樹 | 完成 | 進行中 | 未開始 |", "|---|---|---|---|"]
        for t in own:
            st = [n.get("group") for n in t["nodes"]]
            done = sum(1 for n in t["nodes"] if n.get("group") == "done")
            L.append(f"| {esc(t['name'])} | {done}/{len(t['nodes'])} | {sum(1 for n in t['nodes'] if '進行' in (n.get('status_raw') or ''))} | {sum(1 for n in t['nodes'] if (n.get('status_raw') or '').startswith('未'))} |")
        L.append("")
    if mine:
        L += ["### 分到我身上的節點", "", "| 樹 | 節點 | 內容 | 狀態 |", "|---|---|---|---|"]
        for t, n in mine[:25]:
            L.append(f"| {esc(t['name'])} | {esc(n['id'])} | {esc(n['title'][:60])} | {esc(n.get('status_raw'))} |")
        L.append("")
    prs = pr_rows(seat)
    if prs:
        L += ["### 待處理的問題", "", "| 編號 | 問題 | 狀態 |", "|---|---|---|"]
        for r in prs[:15]:
            L.append(f"| {esc(r.get('編號'))} | {esc((r.get('問題') or '')[:60])} | {esc((r.get('狀態') or '')[:40])} |")
        L.append("")
    L += view_block(kind, seat)
    L += ["---", "", "edit：`OB:BH/Harness/WORKTIME/DEFAULT.json`（共用）→ `CLUSTER-" + kind + ".json`（同類）→ `" + seat + ".json`（自己）的 \x22view\x22；可用 {\x22use\x22: \x22範本名\x22} 引用 `WORKTIME/views/` 的範本。"]
    return "\n".join(L) + "\n"


def _stamp_free(text):
    # Compare only the two generator-owned clocks. Dates in seat data remain significant.
    text = re.sub(r"(?m)^updated: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?$",
                  "updated: <generated>", text, count=1)
    return re.sub(r"(?m)^更新：\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?=　這頁自動產生、只讀；)",
                  "更新：<generated>", text, count=1)


def _is_primary_node():
    """單例寫入者跟著 PRIMARY.json 走（R131L42、R131L120）；讀不到指標時沿舊行為只認 node-a。"""
    import json as _json, socket as _socket
    h = (os.environ.get("BH_NODE") or _socket.gethostname()).lower()
    node = "node-a" if (h == "node-a" or h.startswith("node-a")) else h.split(".")[0]
    try:
        prim = _json.loads((WORK / ".bh/Thread/.cluster/PRIMARY.json").read_text(encoding="utf-8"))["primary"].lower()
    except Exception:
        prim = "node-a"
    # Main on D: is Goose's local projection, independent of the primary's own vault.
    local_main = node == "node-a" and (OB / "Main").resolve() == Path("/mnt/d/Work/Obsidian/Main")
    return node == prim or local_main, node, prim

def main():
    _ok, _node, _prim = _is_primary_node()
    if not _ok and not os.environ.get("SEAT_PANELS_FORCE"):
        print("SEAT_PANELS SKIP：只在主節點寫（本機 %s，主節點 %s）" % (_node, _prim)); return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("--seat")
    a = ap.parse_args()
    import target_tree as tt
    trees = tt.compute()
    import importlib.util
    spec = importlib.util.spec_from_file_location("cold_panel", WORK / ".bh/scripts/po/cold-panel.py")
    overview = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(overview)
    rows = overview.seat_pages()
    seats = [(row["kind"], row["seat"]) for row in rows]
    by_seat = {row["seat"]: row for row in rows}
    stalls = []
    for kind, seat in seats:
        lr = last_read(kind, seat)
        by_seat[seat]["read_time"] = lr
        if lr and time.time() - lr > 6 * 3600:
            stalls.append(seat)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    for kind, seat in seats:
        if a.seat and seat != a.seat:
            continue
        text = render(kind, seat, trees, stalls, now, by_seat[seat])
        p = OUT / f"{seat}.md"
        # PO-Heron r1572：Arthur 11-27 09:12 WB「sync conflict是怎樣?」——兩節點每輪重寫全部席位頁，頁內帶時間戳，內容永遠不同，
        # Syncthing 就生出衝突副本（11-27 human/cold/panels 155 份）。只有時間戳以外有變才寫。
        try:
            same = p.exists() and _stamp_free(p.read_text(encoding="utf-8")) == _stamp_free(text)
        except OSError:
            same = False
        if same:
            continue
        tmp = p.with_name("." + p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
        n += 1
    print("SEAT_PANELS WROTE", n, OUT)


if __name__ == "__main__":
    main()
