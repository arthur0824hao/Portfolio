#!/usr/bin/env python3
"""Render one seat's panel without replacing other seats' published heads.

Output: OB:BH/human/Panels/<seat>.md with that seat's local head/release/cry.
PANELS.md is a deterministic registry index: foreign runtime state belongs on
the page published by that seat, not a projection of this host's local state.
panel.py passes its current seat after each head and release.
    python3 panel-board.py --seat Raven
"""
import argparse, json, os, sys, time
from datetime import datetime
from pathlib import Path
WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
sys.path.insert(0, str(WORK / ".bh/scripts/po"))
import importlib.util
spec = importlib.util.spec_from_file_location("panel", WORK / ".bh/scripts/po/panel.py")
panel = importlib.util.module_from_spec(spec); spec.loader.exec_module(panel)
wt = panel.wt
OUT = WORK / "Obsidian/BH/human/Panels"  # R131L116 human/agent
STATE = panel.STATE

def seats():
    reg = json.loads((WORK / "Obsidian/BH/Harness/current/REGISTRY/CURRENT-SEATS.json").read_text(encoding="utf-8"))
    out = []
    for k in ("Heron", "Goose", "Agent", "Finch", "Wren"):
        v = reg.get(k) or {}
        names = list(v.keys()) if isinstance(v, dict) else [x if isinstance(x, str) else (x.get("id") or x.get("seat")) for x in v]
        out += [(k, n) for n in names if n]
    return out

def _j(p):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except Exception: return None

def _ago(iso):
    if not iso: return "—"
    try:
        s = time.time() - datetime.fromisoformat(iso).timestamp()
    except Exception: return iso
    return f"{int(s//60)} 分前" if s < 3600 else (f"{s/3600:.1f} 小時前" if s < 86400 else f"{s/86400:.1f} 天前")

def _text(x):
    t = x.get("desc") or (x.get("manual") if isinstance(x.get("manual"), str) else "") or ""
    return t.replace("\n", " ").replace("|", "／")

def _esc(s):
    s = str(s or "").replace("|", "／").replace("\n", " ")
    for a, z in (("[[", "［［"), ("]]", "］］"), ("%%", "％％"), ("==", "＝＝"), ("<", "＜"), (">", "＞")):
        s = s.replace(a, z)
    return s

def _tree_section(tt):
    if not tt:
        return []
    L = ["", "## Target tree（bh-engine 自動分組，R131L129）", ""]
    for e in tt.get("errors") or []:
        L.append(f"- ⚠ {_esc(e)}")
    names = {"self": "本輪自己做", "husk": "近→husk", "node-a": "遠／雜事→Goose", "arthur": "Arthur"}
    own = tt.get("own") or {}
    if tt.get("trees"):
        L += [f"本席 tree：{'、'.join(tt['trees'])}", "", "| 組 | 節點 | 交給 | 內容 | 狀態 |", "|---|---|---|---|---|"]
        for g in ("self", "husk", "node-a", "arthur"):
            for it in own.get(g) or []:
                flag = ("　⚠" + "；".join(it["flags"])) if it.get("flags") else ""
                L.append(f"| {names[g]} | {it['tree']}/{it['id']} | {it['who']} | {_esc(it['title'])[:80]} | {_esc(it['status_raw'])[:40]}{_esc(flag)} |")
    if tt.get("assigned"):
        L += ["", "### 派到本席的節點", "", "| 來自 | 節點 | 組 | 內容 | 狀態 |", "|---|---|---|---|---|"]
        for it in tt["assigned"]:
            L.append(f"| {it['owner']} | {it['tree']}/{it['id']} | {names.get(it['group'], it['group'])} | {_esc(it['title'])[:80]} | {_esc(it['status_raw'])[:40]} |")
    return L


def _publish(path, text, stable, stamp):
    """Ignore only generated clock fields. Record the exact previous output outside the vault."""
    import hashlib
    digest = lambda data: hashlib.sha256(data).hexdigest()
    state = WORK / ".bh/state/panel-projections"
    state.mkdir(parents=True, exist_ok=True)
    record = state / (path.name + ".json")
    try:
        last = json.loads(record.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        last = {}
    if not isinstance(last, dict):
        last = {}
    before = path.read_bytes() if path.exists() else None
    previous = digest(before) if before is not None else None
    key = digest(stable.encode("utf-8"))
    known = previous is not None and previous == last.get("file")
    same = known and key == last.get("body") and str(last.get("stamp","")) <= stamp
    if not same:
        if before is not None and not known and before != text.encode("utf-8"):
            saved = state / (path.name + "." + previous + ".previous")
            if not saved.exists():
                saved.write_bytes(before)
            if saved.read_bytes() != before:
                raise RuntimeError("PANEL_BACKUP_FAILED")
            print("PANEL_UNTRACKED_OR_EDITED", path, saved, file=sys.stderr)
        if before != text.encode("utf-8"):
            tmp = path.with_name("." + path.name + "." + str(os.getpid()) + ".tmp")
            tmp.write_bytes(text.encode("utf-8"))
            if (path.read_bytes() if path.exists() else None) != before:
                tmp.unlink()
                raise RuntimeError("PANEL_CHANGED_DURING_RENDER")
            os.replace(tmp, path)
        last = {"file": digest(text.encode("utf-8")), "body": key, "stamp": stamp}
    if not same or path == WORK / "Obsidian/Main/human/cold/Panel.md":
        tmp = record.with_suffix("." + str(os.getpid()) + ".tmp")
        tmp.write_text(json.dumps(last), encoding="utf-8")
        os.replace(tmp, record)
    return not same and before != text.encode("utf-8")

def render(selected_seat):
    roster = seats()
    selected = [(kind, seat) for kind, seat in roster if seat == selected_seat]
    if len(selected) != 1:
        raise ValueError("PANEL_SEAT_NOT_UNIQUE:" + selected_seat)
    OUT.mkdir(parents=True, exist_ok=True)
    disabled = set()
    st = _j(WORK / ".bh/Thread/Heron/PO-Heron/Plan/thread-stall.json") or {}
    d = st.get("disable") or {}
    disabled = set(d.keys() if isinstance(d, dict) else d)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    for kind, seat in selected:
        p = panel.compile_panel(seat)
        h = _j(STATE / f"{seat}.json"); r = _j(STATE / f"{seat}.release.json")
        cry = STATE / f"{seat}.cry.md"
        heads = [x for x in p["items"] if x["phase"] == "head"]; tails = [x for x in p["items"] if x["phase"] == "tail"]
        status = "disable" if seat in disabled else ("從沒跑過 panel" if not h else
                 ("已放行" if panel.matching_release(seat, h, r) else "head 之後還沒放行"))
        pre = (h or {}).get("pre") or {}
        tt = pre.get("target_tree") or {}
        cnt = tt.get("counts") or {}
        L = ["---", f"seat: {seat}", f"kind: {kind}", f"status: {status}", f"head_at: {(h or {}).get('head_at') or ''}",
             f"cards: {len(pre.get('cards') or [])}", f"letters: {len(pre.get('letters') or [])}",
             f"tt_self: {cnt.get('self', 0)}", f"tt_husk: {cnt.get('husk', 0)}", f"tt_goose: {cnt.get('node-a', 0)}",
             f"tt_assigned: {cnt.get('assigned', 0)}", "---", "",
             f"# {seat} 的 panel", "", f"更新：{now}（僅此席位的 panel head／tail 更新本頁）", "",
             f"- 類別：{kind}　狀態：**{status}**", "- 組成層："]
        for k, v in p["layers"].items():
            L.append(f"  - {k}：{v.replace(str(WORK) + '/Obsidian/', 'OB:') if v else '（無）'}")
        if p.get("refused_disable"): L.append(f"- 想關但被拒（GLOBAL 核心項不能關）：{', '.join(p['refused_disable'])}")
        for name, items in (("開頭（head）", heads), ("收尾（tail）", tails)):
            L += ["", f"## {name}：{len(items)} 項", "", "| # | 項目 | 來自 | 機器檢查 | 內容 |", "|---|---|---|---|---|"]
            for i, x in enumerate(items, 1):
                L.append(f"| {i} | {x.get('id')} | {x['layer']} | {x.get('check') or ('人工，要寫處置帳' if x.get('manual') else '—')} | {_text(x)[:300]} |")
        L += ["", "## 最近一次 head", ""]
        if h:
            L += [f"- 時間：{h.get('head_at')}（{_ago(h.get('head_at'))}），第 {h.get('loop')} 圈，Harness {str(h.get('harness'))[:12]}",
                  f"- 當時收件匣 {len(pre.get('letters') or [])} 封、要處理的卡 {len(pre.get('cards') or [])} 張、人工步驟 {len(h.get('manual') or [])} 項"]
            for c in (pre.get("cards") or [])[:15]: L.append(f"  - 卡：{c.get('title','')[:70]}（{c.get('lane')}）")
            for n in (pre.get("letters") or [])[:15]: L.append(f"  - 信：{n}")
        else: L.append("- 還沒跑過")
        L += _tree_section(tt)
        L += ["", "## 最近一次放行", ""]
        L.append(f"- {r.get('release_id')}　{r.get('at')}（{_ago(r.get('at'))}）；帶到下一輪 {len(r.get('carried_to_next_round') or [])} 項" if r else "- 還沒放行過")
        if cry.exists(): L += ["", "## 最近一次 cry", "", cry.read_text(encoding="utf-8")[:2500]]
        text = "\n".join(L) + "\n"
        L[15] = L[15].replace("更新：" + now, "更新：", 1)
        _publish(OUT / f"{seat}.md", text, "\n".join(L) + "\n", now)
    H = ["# 所有 LLM 的 panel", "", "點席位名看由該席位發布的完整 panel；本索引不以本機狀態推測別席的 head。", "",
         "| 類別 | 席位 |", "|---|---|"]
    for kind, seat in roster:
        H.append(f"| {kind} | [{seat}]({seat}.md) |")
    H += ["", "head／tail、最近放行與 cry 都保留在各席原頁；更新一席不重寫其他席位。",
          "各席的設定檔在 OB:BH/Harness/WORKTIME/。"]
    index = OUT / "PANELS.md"
    data = "\n".join(H) + "\n"
    if not index.exists() or index.read_text(encoding="utf-8") != data:
        tmp = index.with_name(f".PANELS.{os.getpid()}.tmp")
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, index)
    return len(selected)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seat", required=True)
    args = parser.parse_args()
    print("seats", render(args.seat), "->", OUT / f"{args.seat}.md")
