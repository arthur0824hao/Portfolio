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


def guard_time(stamp):
    # Goose still runs Python 3.10, which accepts +08:00 but not +0800.
    stamp = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", stamp)
    dt = datetime.fromisoformat(stamp)
    if dt.tzinfo is None:
        raise ValueError("guard timestamp has no timezone")
    return dt


def guard_summary(work, rev):
    state = work / ".bh/state"
    with (state / "harness-guard.jsonl").open("rb") as stream:
        stream.seek(max(0, stream.seek(0, 2) - 65536))
        record = json.loads(stream.read().strip().splitlines()[-1])
    observed = guard_time(record["at"])
    last_failure = None
    with (state / "panel-hooks.jsonl").open("rb") as stream:
        stream.seek(max(0, stream.seek(0, 2) - 262144))
        truncated = bool(stream.tell())
        if truncated:
            stream.readline()
        oldest = None
        incomplete = False
        for line in stream:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                when = guard_time(row["at"])
                oldest = min(oldest, when) if oldest else when
                if row.get("hook") == "harness-guard.py" and row.get("rc") != 0 and when >= observed:
                    last_failure = max(last_failure, when) if last_failure else when
            except (ValueError, KeyError, TypeError):
                incomplete = True
        if not last_failure and (incomplete or (truncated and (not oldest or oldest > observed))):
            raise ValueError("incomplete hook history")
    peers = record["peers"]
    if not peers:
        raise ValueError("guard has no peers")
    details = []
    for host, peer in peers.items():
        if peer.get("skipped"):
            details.append(f"{esc(host)} 暫停檢查")
            continue
        version_matches = (peer.get("after_ok", peer.get("ok")) is True
                           and peer.get("after", peer.get("before")) == record.get("rev"))
        sent = peer.get("trees")
        if isinstance(sent, str) and sent.startswith("FAIL"):
            transfer = "傳送失敗"
        elif type(sent) is int and sent >= 0:
            transfer = f"已傳送 {sent} 份" if sent else "無檔案需傳送"
        else:
            transfer = "沒有傳送紀錄"
        version = "一致" if version_matches else "未確認"
        details.append(f"{esc(host)} 規則版本{version}，任務樹{transfer}")
    line = f"上次同步紀錄 {observed:%m-%d %H:%M}（版本 {esc(record.get('rev'))}）：" + "、".join(details)
    if last_failure:
        line += f"。{last_failure:%m-%d %H:%M} 檢查失敗，目前同步未確認"
    elif not rev or record.get("rev") != rev or record.get("local_ok") is not True:
        line += "。目前版本的同步未確認"
    return "- " + line


def shared_block(trees, stalls):
    rev = None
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
        L.append(guard_summary(WORK, rev))
    except (ValueError, OSError, KeyError, AttributeError, IndexError, TypeError):
        L.append("- 同步狀態未確認，檢查紀錄不完整。")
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


def handoff_block(seat):
    lines = _handoff_text(seat)
    if seat == "PO-Goose" and WORK == Path("~/Work"):
        lines += ["### 本席處理的排程", ""]
        try:
            import po_cron_observation as cron
            lines.extend("- " + esc(line) for line in cron.lines(cron.observe(WORK)))
        except (ImportError, ValueError, OSError, TypeError, KeyError, AttributeError):
            lines.append("- 本機排程讀數不完整，請查 bh engine sense。")
        lines.append("")
    return lines


def artifact_links(value):
    """Only link existing local deliverables. Do not interpret chat as links or follow symlinks."""
    from urllib.parse import quote
    out = []
    for item in value.split('、')[:6]:
        path = item.strip()
        if not re.fullmatch(r'(Main/|D:/Work/(Study|Project)/)[\w./（）() ｜·–-]+\.(?:md|html|pdf|pptx)',path):
            continue
        main = path.startswith('Main/')
        rel = path[5:] if main else path[8:]
        root = OB / 'Main' if main else Path('/mnt/d/Work')
        if main and OB == Path('~/Work/Obsidian'):
            root = Path('/mnt/d/Work/Obsidian/Main')
        if not rel or any(not x or x.startswith('.') for x in rel.split('/')):
            continue
        dest = root
        try:
            for part in rel.split('/'):
                dest = dest / part
                if dest.is_symlink():
                    break
            else:
                if dest.is_file() and dest.resolve(strict=True) == dest:
                    url = ('obsidian://open?vault=Main&file=' + quote(rel)) if main else 'file:///D:/Work/' + quote(rel)
                    out.append('[' + dest.name + '](' + url + ')')
        except (OSError, RuntimeError):
            continue
    return out


def _handoff_text(seat):
    """The current work comes from the public handoff. A release only describes its own head."""
    lines = [f"### {seat} 交接", ""]
    link = f"[本席 hot](obsidian://open?vault=BH&file=agent/{seat}/hot/%E6%9C%AC%E8%BC%AA)"
    try:
        import round_handoff
        from worktime_wake import workspace_source
        try:
            observed = round_handoff.sync_seat(WORK, seat)
        except (ImportError, AttributeError, OSError, ValueError, RuntimeError, TypeError, KeyError):
            observed = {"state": "UNKNOWN"}
        if observed.get("wake") == "OBSERVED":
            prev = "已帶入上次交接" if observed["carried"] else "未核實帶入上次交接"
            lines += [f"{observed['wake_at']} 本輪已執行 wake，{prev}。", ""]
        elif observed.get("wake") == "NOT_OBSERVED":
            lines += ["本機未見這輪的 wake 紀錄。", ""]
        elif observed.get("wake") == "UNKNOWN":
            lines += ["這輪的 wake 紀錄待核對。", ""]
        if observed.get("state") == "MISSING_FIELDS":
            at = str(observed.get("at") or "")[:16].replace("T", " ")
            turn = observed.get("turn") or ""
            ref = f"（輪次 {turn[:12]}）" if re.fullmatch(r"[0-9a-f-]{36}", turn) else ""
            note = "最近完成的對話缺少交接欄位"
            if observed.get("gap") == "NO_EXPLICIT_OR_VALID_DRAFT":
                note += "，也沒有可用的同輪交接草稿"
            elif observed.get("gap") == "NOT_PROJECTED":
                note = "最近完成的對話有交接，尚未寫入本席 hot"
            action = ("下輪由本席在結束前用 `bh worktime handoff` 提交該輪成果、下一步和等待對象。"
                      if observed.get("gap") == "NO_EXPLICIT_OR_VALID_DRAFT" else "")
            lines += [f"{at} {note}{ref}。{action}", ""]
        text = workspace_source(WORK, seat)["summary"]["hot"].get("text", "")
        if text.count(round_handoff.BEGIN) != 1 or text.count(round_handoff.END) != 1:
            raise ValueError("missing or ambiguous handoff")
        body, end, _ = text.partition(round_handoff.BEGIN)[2].partition(round_handoff.END)
        stamp = re.search(r"^輪次　(\d{4}-\d\d-\d\d \d\d:\d\d)$", body, re.M)
        source = re.search(r"^來源　(.+)$", body, re.M)
        if not end or not stamp or not source:
            raise ValueError("incomplete handoff")
        fields = round_handoff.marked_fields(body)
        when = datetime.fromisoformat(stamp[1])
    except (ImportError, AttributeError, OSError, ValueError, TypeError, KeyError):
        return lines + [f"{link} 尚未讀到含時間與來源的交接。", ""]
    if observed.get("state") == "ACTIVITY":
        lines += [f"最後活動 {observed['at']}，尚未讀到這輪結束。以下是上次交接。", ""]
    elif observed.get("state") == "STARTED":
        lines += ["新一輪已開始，以下是上次交接。", ""]
    elif observed.get("state") not in {"MATCHED", "MISSING_FIELDS"}:
        lines += ["上次交接已留存，最近對話進度待核對。", ""]
    if observed.get("state") == "MISSING_FIELDS":
        lines += ["#### 歷史交接（與最近一輪不同）", ""]
    if round_handoff.handoff_origin(text) == "PO_SUPPLEMENT":
        lines += ["下列三欄由 PO 補錄，尚待本席核對。", ""]
    lines += [f"{when:%Y-%m-%d %H:%M} · {link}", ""]
    for key in ("本輪完成", "下一步", "等誰"):
        lines.append(f"- **{key}**　{esc(fields.get(key) or '本輪未填')}")
    if fields.get("交付物"):
        links = artifact_links(fields["交付物"])
        if len(links) < len(fields["交付物"].split("、")):
            links.append("另有項目請回本席 hot 核對")
        lines.append("- **交付物**　" + "、".join(links))
    lines += ["", f"來源　{esc(source[1])}", ""]
    return lines


def render(kind, seat, trees, stalls, now, old, shared=None):
    lr = old["read_time"] if "read_time" in old else last_read(kind, seat)
    cir, cir_at, nxt = circuit(kind, seat)
    L = ["---", f"seat: {seat}", f"kind: {kind}", "view: read", "generated_by: .bh/scripts/po/seat-panels.py", f"updated: {now}", "---", "",
         f"# {seat}", "", f"更新：{now[:16].replace('T', ' ')}　這頁自動產生、只讀；要改想看的東西，改 Harness WORKTIME 的 view（見最下面）。", ""]
    L += [f"[[human/cold/席位工作台/{seat}|開啟可自行編排的工作台]]", ""]
    L += shared if shared is not None else shared_block(trees, stalls)
    L += ["## 基礎", ""]
    head_at = esc((old.get("head_at") or "—")[:16])
    status = esc(old.get("status") or "—")
    if old.get("handoff"):
        L += old["handoff"] + ["### 最近一次正式流程", ""]
        if status == "head 之後還沒放行":
            status = "尚未查到該輪放行紀錄"
        L.append(f"- {head_at.replace('T', ' ')} 開工，{status}" if old.get("head_at") else f"- {status}")
    else:
        L.append(f"- 狀態：{status}；最近 head：{head_at}")
    def count(key):
        return old[key] if old.get(key) is not None else "待核"
    L += ["", f"### 本機收件現況（{esc(old.get('inbox_node') or '節點待核')}）", "",
          f"- 根目錄有 {count('letter')} 封 Thread、{count('action')} 件待處理回件與警告、{count('doctor')} 個 Doctor 通知、{count('review')} 個待核檔。",
          f"- 另有 {count('root_machine')} 件回件與通知待分流。`machine/` 留存 {count('stored')} 份 ZIP，不計入未讀。",
          f"- `read/` 最近檔案時間為 {ago(lr)}。",
          f"- circuit：{esc(cir or '—')}" + (f"（Plan 更新 {esc(str(cir_at)[:16])}）" if cir_at else ""),
          ""]
    if old.get("inbox_metadata"):
        from panel_inbox import inbox_line
        L += ["- " + esc(inbox_line(old["inbox_metadata"])), ""]
    if old.get("transferred_count"):
        L += [f"- 上述 Thread 含停用席位轉交的 {count('transferred_count')} 封，已計入一次。", ""]
    if kind == "Goose" and seat in ("PO-Goose","Portal-Goose","Study-Goose"):
        try:
            import thread_sync_view
            message = thread_sync_view.note(thread_sync_view.pending(WORK,seat))
            if message:
                L += ["- "+esc(message), ""]
        except ImportError:
            L += ["- 本機收件同步狀態未取得。", ""]
    if old.get("notice_topics"):
        names = {"wag-binding-fault": "終端綁定異常", "bh-engine-notice": "排程通知", "mobile-vault-conflicts": "手機同步衝突"}
        L += ["- 收件主題（按檔名分組，逐封保留）：" + "、".join(f"{names[t]} {n} 封" for t,n in sorted(old["notice_topics"].items())), ""]
    if old.get("notice_observations"):
        L += ["- " + esc(old["notice_observations"]), ""]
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
    ap = argparse.ArgumentParser()
    ap.add_argument("--seat")
    a = ap.parse_args()
    return publish(only_seat=a.seat)


def publish(*, snapshot=None, handoff_seats=(), only_seat=None):
    _ok, _node, _prim = _is_primary_node()
    if not _ok and not os.environ.get("SEAT_PANELS_FORCE"):
        print("SEAT_PANELS SKIP：只在主節點寫（本機 %s，主節點 %s）" % (_node, _prim)); return 0
    if snapshot is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("cold_panel", WORK / ".bh/scripts/po/cold-panel.py")
        overview = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overview)
        snapshot = overview._snapshot()
        handoff_seats = overview.HANDOFF_SEATS
    trees, rows = snapshot
    seats = [(row["kind"], row["seat"]) for row in rows]
    by_seat = {row["seat"]: dict(row) for row in rows}
    stalls = []
    for kind, seat in seats:
        lr = last_read(kind, seat)
        by_seat[seat]["read_time"] = lr
        if lr and time.time() - lr > 6 * 3600:
            stalls.append(seat)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    shared = shared_block(trees, stalls)
    for kind, seat in seats:
        if only_seat and seat != only_seat:
            continue
        if (_node == "node-a" and kind == "Goose" and seat in handoff_seats
                and by_seat[seat]["status"] != "停用"):
            by_seat[seat]["handoff"] = handoff_block(seat)
        text = render(kind, seat, trees, stalls, now, by_seat[seat], shared)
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
