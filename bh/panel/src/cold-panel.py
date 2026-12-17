#!/usr/bin/env python3
"""Arthur 的 cold 總覽 panel（Arthur 2026-11-21 21:06「cold那邊你新增一個給我的panel」）。

輸出 Obsidian.Main:human/cold/Panel.md：
  - 我的卡（類＝Human）各欄張數：Notion 看板（G4 前的正本）＋只在 Obsidian 的本地卡
  - 每個 LLM 的 panel 有幾張 tkt：最近一次 head 的卡數、收件匣，加上 target tree 自動分組的件數
只在 node-a 上寫（單一寫入者，避免 Syncthing 衝突）；panel.py 每次 head／放行後呼叫，5 分鐘內不重算。
    python3 cold-panel.py [--force]
"""
import argparse, fcntl, json, os, re, socket, sys, time
from datetime import datetime
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
sys.path.insert(0, str(WORK / ".bh/scripts/po"))
OUT = WORK / "Obsidian/Main/human/cold/Panel.md"
PANELS = WORK / "Obsidian/BH/human/Panels"
WRITER_HOST = "node-a"
MIN_GAP = 300
LANE_ORDER = ["Ready", "Active", "Processed", "Issue&&Agenda", "Waiting", "Arthur 已回", "Accepted"]
LANE_NAME = {"Issue&&Agenda": "I&A"}


def _esc(s):
    s = str(s or "").replace("|", "／").replace("\n", " ")
    for a, b in (("[[", "［［"), ("]]", "］］"), ("%%", "％％"), ("==", "＝＝"), ("<", "＜"), (">", "＞")):
        s = s.replace(a, b)
    return s


def _is_writer():
    h = socket.gethostname().lower()
    return h == WRITER_HOST or h.startswith(WRITER_HOST + ".") or os.environ.get("BH_NODE") == WRITER_HOST


def _fm(path):
    try:
        t = path.read_text(encoding="utf-8")
    except Exception:
        return {}, ""
    if not t.startswith("---\n"):
        return {}, t
    end = t.find("\n---", 4)
    fm = {}
    for line in t[4:end].splitlines():
        m = re.match(r"([^:#\s][^:]*):\s*(.*)$", line)
        if m:
            fm[m.group(1).strip()] = m.group(2).strip().strip('"')
    return fm, t[end + 4:]


def notion_human_lanes():
    import worktime as wt  # sets sys.path for wb.*
    from wb.context import context
    from wb.engine_adapter import NotionAdapter
    a = NotionAdapter(context(), "bh-engine.notion-projector")
    counts, cursor = {}, None
    for _ in range(30):
        body = {"page_size": 100, "filter": {"property": "類", "select": {"equals": "Human"}}}
        if cursor:
            body["start_cursor"] = cursor
        r = a.call("POST", f"data_sources/{wt.WPT}/query", body)
        for p in r.get("results", []):
            lane = ((p.get("properties", {}).get("欄", {}) or {}).get("status") or {}).get("name") or "（空）"
            counts[lane] = counts.get(lane, 0) + 1
        if not r.get("has_more"):
            break
        cursor = r.get("next_cursor")
    return counts


def local_human_lanes():
    counts = {}
    main = WORK / "Obsidian/Main"
    for d in ("human/hot", "scrumban/processing", "scrumban/cards"):
        for p in sorted((main / d).glob("*.md")):
            fm, _ = _fm(p)
            if fm.get("類") != "Human" or fm.get("notion"):
                continue  # 有 notion id 的是 Notion 卡的鏡像，Notion 那邊已算
            lane = fm.get("欄") or "（空）"
            counts[lane] = counts.get(lane, 0) + 1
    return counts


def seat_pages():
    from panel_inbox import disabled_seats, oldest_hours, scan
    import importlib.util
    spec = importlib.util.spec_from_file_location("panel_board", WORK / ".bh/scripts/po/panel-board.py")
    pb = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(pb)
        roster = pb.seats()
    except Exception:
        roster = []
    rows = []
    _disabled = disabled_seats(WORK)
    for kind, seat in roster:
        p = PANELS / f"{seat}.md"
        fm, body = _fm(p)
        row = {"kind": kind, "seat": seat, "status": fm.get("status"), "cards": fm.get("cards"),
               "letters": fm.get("letters"), "head_at": fm.get("head_at")}
        if not fm and body:
            m = re.search(r"狀態：\*\*(.+?)\*\*", body); row["status"] = m.group(1) if m else None
            m = re.search(r"當時收件匣 (\d+) 封、要處理的卡 (\d+) 張", body)
            if m:
                row["letters"], row["cards"] = m.group(1), m.group(2)
            m = re.search(r"- 時間：(\S+?)（", body); row["head_at"] = m.group(1) if m else None
        if not p.exists():
            row["status"] = "沒有頁面"
        # r1413：狀態每次現算，不吃該席舊頁（舊頁只在該席自己跑 head/tail 時才改，會留下過期的 disable／未放行）
        try:
            h = pb._j(pb.STATE / f"{seat}.json")
            r = pb._j(pb.STATE / f"{seat}.release.json")
            local_at = (h or {}).get("head_at") or ""
            published_at = row.get("head_at") or ""
            latest_is_published = False
            if published_at and row["status"] in ("已放行", "head 之後還沒放行"):
                try:
                    published_time = datetime.fromisoformat(published_at)
                    latest_is_published = published_time.tzinfo is not None and (
                        not local_at or published_time > datetime.fromisoformat(local_at))
                except (TypeError, ValueError):
                    pass
            if seat in _disabled:
                row["status"] = "停用"
            else:
                if latest_is_published:
                    pass  # The published foreign head can be newer than this node's cache.
                elif not h:
                    row["status"] = "本機沒有開工讀數"
                elif pb.panel.matching_release(seat, h, r):
                    row["status"] = "已放行"
                else:
                    row["status"] = "head 之後還沒放行"
            row["head_at"] = (published_at if latest_is_published else local_at) or None
        except Exception:
            pass
        root = WORK / ".bh/Thread" / kind / seat
        groups, errors = scan(root, kind, seat)
        row["inbox"] = None if errors else sum(len(groups[key]) for key in ("letter", "action", "doctor"))
        row["returns"] = None if errors else sum(len(groups[k]) for k in ("returns", "notice", "stored"))
        row["doctor"] = None if errors else len(groups["doctor"])
        row["review"] = None if errors else len(groups["review"])
        row["oldest_h"] = oldest_hours(groups["letter"] + groups["action"] + groups["doctor"])
        row["scan_errors"] = errors
        # Count only filenames from this scan. A repeated subject never closes a Thread.
        topics = {}
        if not errors:
            for records in groups.values():
                for entry in records:
                    if entry.get("location") != "root":
                        continue
                    matched = re.fullmatch(r"(.+)-([a-f0-9]{12})[.]zip", entry["name"])
                    for topic in ("wag-binding-fault", "bh-engine-notice", "mobile-vault-conflicts"):
                        if matched and entry["name"].endswith("-" + topic + "-" + matched[2] + ".zip"):
                            topics[topic] = topics.get(topic, 0) + 1
        row["notice_topics"] = topics
        rows.append(row)
    return rows


def seat_row(row, tree, registry, limits):
    seat = row['seat']
    cells = [row['kind'], f"[[panels/{seat}\\|{seat}]]", _esc(row.get('status') or '—'),
             wake_cell(row['kind'], seat, registry, limits), row.get('cards') or '—']
    cells.extend(row[k] if row.get(k) is not None else '—'
                 for k in ('inbox', 'returns', 'doctor', 'review', 'oldest_h'))
    cells.extend(tree.get(k) or '' for k in ('self', 'husk', 'node-a'))
    cells.append(_ago(row.get('head_at')))
    return '| ' + ' | '.join(map(str, cells)) + ' |'


def _ago(iso):
    if not iso:
        return "—"
    try:
        s = time.time() - datetime.fromisoformat(iso).timestamp()
    except Exception:
        return _esc(iso)
    return f"{int(s // 60)} 分前" if s < 3600 else (f"{s / 3600:.1f} 小時前" if s < 86400 else f"{s / 86400:.1f} 天前")


COUNTS = {}
JSON_OUT = WORK / ".bh/state/panel-arthur.json"


def self_wake():
    """Arthur 11-24 18:07「所有h都要有自醒頻率登記 最短30分鐘 最長一天」。"""
    try:
        import yaml
        d = yaml.safe_load((WORK / ".bh/config/self-wake.yaml").read_text(encoding="utf-8")) or {}
    except Exception:
        return {}, (30, 1440)
    lim = d.get("limits") or {}
    return d.get("seats") or {}, (int(lim.get("min_minutes", 30)), int(lim.get("max_minutes", 1440)))


def wake_cell(kind, seat, reg, lim):
    if kind != "Heron":
        return "—"
    e = (reg.get(seat) or {})
    v = e.get("every_min")
    if seat not in reg:
        return "**未登記**"
    if v is None:
        return "不自醒（停用）"
    try:
        v = int(v)
    except (TypeError, ValueError):
        return "**格式錯**"
    if not (lim[0] <= v <= lim[1]):
        return f"**{v} 分（超出 {lim[0]}–{lim[1]}）**"
    return f"{v // 60} 小時" if v % 60 == 0 and v >= 60 else f"{v} 分"


def render():
    import target_tree as tt
    trees = tt.compute()
    per = {}
    for t in trees:
        for n in t["nodes"]:
            g, who = n.get("group"), n.get("who")
            if g in (None, "done"):
                continue
            if t["owner"] == who or g == "self":
                per.setdefault(t["owner"], {}).setdefault("self", 0)
                per[t["owner"]]["self"] += 1
            elif who:
                per.setdefault(who, {}).setdefault(g, 0)
                per[who][g] += 1
    notes = []
    try:
        nl = notion_human_lanes()
    except Exception as exc:
        nl = None
        notes.append(f"Notion 讀不到（{type(exc).__name__}），這次只算 Obsidian 本地卡")
    ll = local_human_lanes()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    L = ["---", "seat: PO-Heron", "kind: view", "generated_by: .bh/scripts/po/cold-panel.py", f"updated: {now}", "---", "",
         "# panel.Arthur", "", f"更新：{now[:16].replace('T', ' ')}。有席位在 node-a 跑 panel head／放行時自動重算，最快 5 分鐘一次。", ""]
    rows = seat_pages()
    L += ["[[human/cold/席位工作台/總覽|開啟每席可自行編排的工作台]]", ""]
    # PO-Heron r1561：Arthur 2026-11-26 11:41「我panel那邊單開一個thread.llm吧  放名字就好 我要快速知道要叫誰」
    try:
        import subprocess as _sp2
        _tl = json.loads(_sp2.run([sys.executable, str(WORK / ".bh/scripts/po/thread-llm.py"), "--caller", "Arthur"], capture_output=True, text=True, timeout=60).stdout)
        _off = {r["seat"] for r in rows if r.get("status") == "停用"}
        if _tl.get("scan_errors"):
            notes.append("收件匣待核對：" + "、".join(item["seat"] for item in _tl["scan_errors"]))
        active = [item for item in _tl.get("thread_llm", []) if item["seat"] not in _off]
        groups = {
            "H": [item["seat"] for item in active if item.get("kind") == "Heron"],
            "G": [item["seat"] for item in active if item.get("kind") == "Goose"],
            "Wren": [item["seat"] for item in active if item.get("kind") == "Wren"],
            "Agent": [item["seat"] for item in _tl.get("husk_waiting", []) if item["seat"] not in _off],
        }
        L += ["## thread.llm（要叫誰）", ""]
        for name, pending in groups.items():
            value = "、".join(pending) if pending else "—"
            if name == "Wren" and not pending:
                title = "討論卷｜W-side 給 H-side 的視覺化與文字初稿怎麼交接"
                main_vault = WORK / "Obsidian/Main"
                lanes = ("human/hot", "scrumban/processing", "scrumban/accepted")
                if any((main_vault / lane / f"{title}.md").is_file() for lane in lanes):
                    value = f"[[{title}|PO-Wren 的討論卷]]"
            L.append(f"- **{name}**　{value}")
        L.append("")
    except Exception as exc:
        L += ["## thread.llm（要叫誰）", "", f"（算不出來：{type(exc).__name__}）", ""]
    L += ["## 我的卡（類＝Human）", "", "| 欄 | 張數 | Notion | 只在 Obsidian |", "|---|---|---|---|"]
    lanes = list(LANE_ORDER) + sorted((set((nl or {}).keys()) | set(ll.keys())) - set(LANE_ORDER))
    for lane in lanes:
        a, b = (nl or {}).get(lane, 0), ll.get(lane, 0)
        if lane not in LANE_ORDER and not (a or b):
            continue
        name = LANE_NAME.get(lane, lane)
        L.append(f"| {'**' + name + '**' if lane == 'Ready' else _esc(name)} | {a + b} | {a if nl is not None else '讀不到'} | {b} |")
        COUNTS[lane] = a + b
    L += ["", "Ready 是你唯一的起點；其他欄是給你看的進度。", ""]
    L += ["## 各 LLM 的 panel", "",
          "panel 卡＝該席最近一次 head 要處理的卡；收件匣＝本節點已核對格式與收件席的 Thread；機器欄統計 machine/ 留存與根目錄已核實的 Weaver 回件及自動通知；留在根目錄的 Doctor 與待核檔另列。最舊信依檔案時間估算（小時）；target tree 三組＝bh-engine 依進度自動算（R131L129）：本輪＝Heron 自己這輪做、近＝快碰到交 husk、遠＝雜事／GTH／很遠交 Goose。", "",
          "| 類別 | 席位 | 狀態 | 自醒頻率 | panel 卡 | 收件匣（未讀） | 機器留存（含根目錄待分流） | 根目錄 Doctor | 待核檔 | 最舊信（h） | 本輪 | 近（husk） | 遠（Goose） | 最近 head |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    _reg, _lim = self_wake()
    for r in rows:
        c = per.get(r["seat"], {})
        L.append(seat_row(r, c, _reg, _lim))
    L += ["", "點席位名看該席 panel（只讀，自動產生）：共用資訊＋該席基礎資訊（circuit、target tree、P&R）＋該席自己設定想看的。"]
    L += ["", "## Worktime flow（全 LLM）", "", "[[WorktimeFlow|各席 worktime flow 與實作狀況]]：每席 head／tail 有哪些步驟、哪層加的、最後一次跑 panel 的時間（只讀，跟這頁一起更新）。"]
    try:
        import importlib.util as _ilu
        _sp = _ilu.spec_from_file_location("seat_panels", WORK / ".bh/scripts/po/seat-panels.py"); _m = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_m)
        L += [""] + _m.view_block("Human", "Arthur") + ["edit：`OB:BH/Harness/WORKTIME/Arthur.json` 的 \"view\"（可用 {\"use\": \"範本名\"} 引用 `WORKTIME/views/`）。"]
    except Exception as exc:
        L += ["", f"（我想看的：讀不到設定，{type(exc).__name__}）"]
    if notes:
        L += [""] + [f"- {n}" for n in notes]
    return "\n".join(L) + "\n"


def _mirror_counts():
    """PO-Heron 12-08 00:15（incident EP live auth-get）：公開 WB 由 node-c 供應，/api/arthur/panel-counts 讀本機
    .bh/state/panel-arthur.json；這檔只在 node-a 寫、.bh/state 不同步，node-c 上一直沒有 → 登入後 503。
    非寫入節點每輪 ssh 直讀 node-a 那份（同 hot-mover _live_heartbeat 的做法），驗過形狀才原子寫入本機；讀不到就不動。"""
    if os.environ.get("BH_COLD_PANEL_NO_SSH") == "1":
        return "off"
    import subprocess
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", WRITER_HOST,
                            "cat Work/.bh/state/panel-arthur.json"], capture_output=True, text=True, timeout=12)
    except Exception as exc:
        return "ssh-" + type(exc).__name__
    if r.returncode != 0:
        return "ssh-rc%d" % r.returncode
    try:
        v = json.loads(r.stdout)
    except ValueError:
        return "invalid-json"
    lanes = v.get("lanes") if isinstance(v, dict) else None
    keep = ("Ready", "Active", "Processed", "Issue&&Agenda")
    if (not isinstance(lanes, dict) or set(lanes) != set(keep)
            or any(type(lanes[k]) is not int or lanes[k] < 0 for k in keep)
            or v.get("panel") != "Obsidian.Main:human/cold/Panel.md" or not isinstance(v.get("updated"), str)):
        return "invalid-shape"
    text = json.dumps(v, ensure_ascii=False, indent=1) + "\n"
    try:
        if JSON_OUT.read_text(encoding="utf-8") == text:
            return "same"
    except OSError:
        pass
    JSON_OUT.parent.mkdir(parents=True, exist_ok=True)
    jt = JSON_OUT.with_name("." + JSON_OUT.name + ".tmp"); jt.write_text(text, encoding="utf-8"); os.replace(jt, JSON_OUT)
    return "wrote"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args()
    if a.stdout:
        sys.stdout.write(render()); return 0
    if not _is_writer():
        print("COLD_PANEL SKIP：只在 node-a 寫；panel-arthur.json 鏡像", _mirror_counts()); return 0
    if not a.force and OUT.exists() and time.time() - OUT.stat().st_mtime < MIN_GAP:
        print("COLD_PANEL SKIP：5 分鐘內剛算過"); return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lock = open(WORK / ".bh/state/cold-panel.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("COLD_PANEL SKIP：另一個在算"); return 0
    text = render()
    tmp = OUT.with_name("." + OUT.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, OUT)
    # Arthur 2026-11-22 01:05：WB.web 撤掉「要你決定／要你作」，只投影各欄數量，來源就是 panel.Arthur。
    keep = ("Ready", "Active", "Processed", "Issue&&Agenda")
    data = {"updated": datetime.now().astimezone().isoformat(timespec="seconds"), "lanes": {k: COUNTS.get(k, 0) for k in keep},
            "panel": "Obsidian.Main:human/cold/Panel.md"}
    jt = JSON_OUT.with_name("." + JSON_OUT.name + ".tmp"); jt.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); os.replace(jt, JSON_OUT)
    print("COLD_PANEL WROTE", OUT, len(text))
    try:
        import subprocess
        subprocess.run([sys.executable, str(WORK / ".bh/scripts/po/seat-panels.py")], timeout=120, capture_output=True, check=True)
        subprocess.run([sys.executable, str(WORK / ".bh/scripts/po/worktime-board.py")], timeout=120, capture_output=True)
    except Exception as exc:
        print("SEAT_PANELS_FAIL", type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
