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
try:
    from return_worktime import DESKTOP_SEATS as HANDOFF_SEATS
except ImportError:
    HANDOFF_SEATS = ()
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
    for d in ("human/hot", "human/hot/card", "scrumban/processing", "scrumban/cards"):
        for p in sorted((main / d).glob("*.md")):
            fm, _ = _fm(p)
            if (fm.get("類") != "Human" and fm.get("role") != "card") or fm.get("notion"):
                continue  # 有 notion id 的是 Notion 卡的鏡像，Notion 那邊已算
            lane = fm.get("欄") or "（空）"
            counts[lane] = counts.get(lane, 0) + 1
    return counts


def inbox_counts(groups, errors):
    # Preserve historical totals for callers. Visible categories are disjoint.
    counts = {k: None if errors else len(groups[k])
              for k in ("letter", "action", "doctor", "review", "stored")}
    counts["root_machine"] = None if errors else len(groups["returns"]) + len(groups["notice"])
    counts["inbox"] = None if errors else sum(counts[k] for k in ("letter", "action", "doctor"))
    counts["returns"] = None if errors else counts["stored"] + counts["root_machine"]
    return counts


def seat_pages():
    from panel_inbox import disabled_seats, oldest_hours, scan, inbox_metadata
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
            # The published page may belong to a different round from the local head.
            if not latest_is_published:
                pre = (h or {}).get("pre") or {}
                for key in ("cards", "letters"):
                    row[key] = str(len(pre[key])) if isinstance(pre.get(key), list) else None
        except Exception:
            pass
        root = WORK / ".bh/Thread" / kind / seat
        groups, errors = scan(root, kind, seat)
        row.update(inbox_counts(groups, errors))
        row["inbox_metadata"] = inbox_metadata(groups["letter"], errors)
        if not errors:
            row["transferred_count"] = sum(bool(x.get("transferred_from")) for x in groups["letter"])
        row["inbox_node"] = "node-a.wsl" if _is_writer() else socket.gethostname().split(".")[0]
        row["oldest_h"] = oldest_hours(groups["letter"] + groups["action"] + groups["doctor"])
        row["scan_errors"] = errors
        # Count only filenames from this scan. A repeated subject never closes a Thread.
        topics = {}
        notice_files = []
        if not errors:
            for records in groups.values():
                for entry in records:
                    if entry.get("location") != "root":
                        continue
                    matched = re.fullmatch(r"(.+)-([a-f0-9]{12})[.]zip", entry["name"])
                    for topic in ("wag-binding-fault", "bh-engine-notice", "mobile-vault-conflicts"):
                        if matched and entry["name"].endswith("-" + topic + "-" + matched[2] + ".zip"):
                            topics[topic] = topics.get(topic, 0) + 1
                            if not entry.get("reason"):
                                notice_files.append((entry["name"], entry.get("mtime")))
        row["notice_topics"] = topics
        if topics and len(notice_files) == sum(topics.values()):
            # Optional historical context only. Never substitute this for classify()/review.
            try:
                from panel_notice_digest import load, describe
                snapshot = load(WORK, kind, seat, pairs=notice_files, topics=topics)
                if snapshot:
                    row["notice_observations"] = describe(snapshot)
            except ImportError:
                pass
        rows.append(row)
    return rows


def seat_row(row, tree, registry, limits):
    seat = row['seat']
    cells = [row['kind'], f"[[panels/{seat}\\|{seat}]]", _esc(row.get('status') or '—'),
             wake_cell(row['kind'], seat, registry, limits), row.get('cards') or '—']
    cells.extend(row[k] if row.get(k) is not None else '—'
                 for k in ('letter', 'action', 'doctor', 'review', 'root_machine', 'stored', 'oldest_h'))
    cells.extend(tree.get(k) or '' for k in ('self', 'husk', 'node-a'))
    head = _ago(row.get('head_at'))
    if row.get('notice_observations'):
        head += '；歷史觀察（非未讀）：' + _esc(row['notice_observations'])
    cells.append(head)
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


def _snapshot():
    import target_tree as tt
    return tt.compute(), seat_pages()


def _seat_panels():
    import importlib.util
    spec = importlib.util.spec_from_file_location("seat_panels", WORK / ".bh/scripts/po/seat-panels.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _publish_seats(snapshot):
    _seat_panels().publish(snapshot=snapshot, handoff_seats=HANDOFF_SEATS)


def _refresh_seats(snapshot):
    # Keep the former child process and its timeout, without an extra CLI for
    # importing arbitrary snapshots or a second trip through the source readers.
    import multiprocessing
    child = multiprocessing.get_context("spawn").Process(target=_publish_seats, args=(snapshot,))
    child.start()
    child.join(120)
    if child.is_alive():
        child.kill()
        child.join()
        raise TimeoutError("seat-panels")
    if child.exitcode:
        raise RuntimeError("seat-panels")


def render(snapshot=None):
    trees, rows = _snapshot() if snapshot is None else snapshot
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
         "# panel.Arthur", "", f"更新：{now[:16].replace('T', ' ')}。各席分頁只在內容有變時更新時間。交接時間看上一次完成的對話，是否帶入看本輪 wake。", ""]
    if (WORK / "Obsidian/Main/human/hot/slides/Arthur｜醒來.md").is_file():
        L += ["```meta-bind-button", "label: 醒來 · 在獨立視窗接續", "style: primary",
              "actions:", "  - type: command", "    command: bh-engine-obsidian-slide:arthur-wake",
              "```", ""]
    shortcuts = ["[從 WB 接續](https://<PRIVATE_HOST>/workbench#wake)",
                 "[[#我的卡（類＝Human）|處理自己的卡]]",
                 "[[#thread.llm（要叫誰）|看哪些席位有信]]",
                 "[[human/cold/WorktimeFlow|核對開工與放行]]"]
    if any(r["seat"] == "PO-Goose" and r["status"] != "停用" for r in rows):
        shortcuts.append("[[human/cold/panels/PO-Goose#本席處理的排程|查排程異常]]")
    L += ["　·　".join(shortcuts), "",
          "[[human/cold/席位工作台/總覽|開啟每席可自行編排的工作台]]", ""]
    active_goose = {r["seat"] for r in rows if r["kind"] == "Goose" and r["status"] != "停用"}
    for seat in sorted(HANDOFF_SEATS):
        if seat in active_goose:
            L += [f"![[human/cold/panels/{seat}#{seat} 交接]]", ""]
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
            "G": [item["seat"] for item in active if item.get("kind") == "Goose" and item["seat"] in HANDOFF_SEATS],
            "Wren": [item["seat"] for item in active if item.get("kind") == "Wren"],
        }
        L += ["## thread.llm（要叫誰）", "",
              "以下列出有信的席位。一般來信等席位醒來處理，只有需要即時行動或 Thread 送不達才用直訊。", ""]
        for name, pending in groups.items():
            value = "、".join(pending) if pending else "—"
            if name == "Wren" and not pending:
                title = "討論卷｜W-side 給 H-side 的視覺化與文字初稿怎麼交接"
                main_vault = WORK / "Obsidian/Main"
                lanes = ("human/hot", "scrumban/processing", "scrumban/accepted")
                if any((main_vault / lane / f"{title}.md").is_file() for lane in lanes):
                    value = f"[[{title}|PO-Wren 的討論卷]]"
            L.append(f"- **{name}**　{value}")
        parked = [item["seat"] for item in active if item.get("kind") == "Goose" and item["seat"] not in HANDOFF_SEATS]
        husks = [item["seat"] for item in _tl.get("husk_waiting", []) if item["seat"] not in _off]
        if parked:
            L.append("- 其他 Goose 有留件，未列入本次恢復　" + "、".join(parked))
        if husks:
            L.append(f"- {len(husks)} 個 Husk 有留件，僅救急時啟動。")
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
          "開工卡取自最近一次正式流程。收件數取自本次 node-a.wsl 本機掃描，不合併其他節點。Thread、待處理回件與警告、Doctor、待核檔、待分流回件與通知分列，互不重計。machine/ 僅統計留存的 ZIP。最舊信依 Thread 檔案時間估算。", "",
          "| 類別 | 席位 | 最近一次流程放行 | 自醒頻率 | 開工卡 | Thread | 回件與警告待處理 | Doctor | 待核檔 | 回件與通知待分流 | machine/ 留存 | 最舊信（h） | 本輪 | 近（husk） | 遠（Goose） | 最近 head |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    _reg, _lim = self_wake()
    for r in rows:
        c = per.get(r["seat"], {})
        L.append(seat_row(r, c, _reg, _lim))
    L += ["", "點席位名看該席 panel（只讀，自動產生）：共用資訊＋該席基礎資訊（circuit、target tree、P&R）＋該席自己設定想看的。"]
    L += ["", "## Worktime flow（全 LLM）", "", "[[WorktimeFlow|各席流程、最近開工與放行狀態]]。點席位看交接。"]
    try:
        _m = _seat_panels()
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

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--notice-episodes", nargs=2, metavar=("KIND", "SEAT"),
                    help="只預覽最近一次通知分組，不掃描目前收件匣、不寫入 Panel")
    a = ap.parse_args()
    if a.notice_episodes:
        from panel_notice_digest import load, describe
        snapshot = load(WORK, *a.notice_episodes)
        if not snapshot:
            print("沒有可用的近期通知摘要。")
            return 1
        print("歷史摘要，未核對即時收件匣。", describe(snapshot))
        return 0
    if a.stdout:
        sys.stdout.write(render()); return 0
    if not _is_writer():
        print("COLD_PANEL SKIP：只在 node-a 寫；panel-arthur.json 鏡像", _mirror_counts()); return 0
    checked = WORK / ".bh/state/panel-projections/Panel.md.json"
    if not a.force and OUT.exists() and checked.exists() and 0 <= time.time() - checked.stat().st_mtime < MIN_GAP:
        print("COLD_PANEL SKIP：5 分鐘內剛算過"); return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lock = open(WORK / ".bh/state/cold-panel.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("COLD_PANEL SKIP：另一個在算"); return 0
    # Same local inputs for the overview and seat pages, including during R0 fallback.
    snapshot = _snapshot()
    text = render(snapshot)
    lines = text.split("\n")
    stamp = lines[4].removeprefix("updated: ")
    datetime.fromisoformat(stamp)
    lines[4] = "updated: "
    lines[9] = lines[9].replace("更新：" + stamp[:16].replace("T", " "), "更新：", 1)
    wrote = _publish(OUT, text, "\n".join(lines), stamp)
    # Arthur 2026-11-22 01:05：WB.web 撤掉「要你決定／要你作」，只投影各欄數量，來源就是 panel.Arthur。
    keep = ("Ready", "Active", "Processed", "Issue&&Agenda")
    data = {"updated": datetime.now().astimezone().isoformat(timespec="seconds"), "lanes": {k: COUNTS.get(k, 0) for k in keep},
            "panel": "Obsidian.Main:human/cold/Panel.md"}
    jt = JSON_OUT.with_name("." + JSON_OUT.name + ".tmp"); jt.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); os.replace(jt, JSON_OUT)
    print("COLD_PANEL WROTE" if wrote else "COLD_PANEL UNCHANGED", OUT, len(text))
    try:
        import subprocess
        _refresh_seats(snapshot)
        flow = [{k: row.get(k) for k in ("kind", "seat", "status", "head_at")} for row in snapshot[1]]
        subprocess.run([sys.executable, str(WORK / ".bh/scripts/po/worktime-board.py"), "--snapshot"],
                       input=json.dumps(flow).encode(), timeout=120, capture_output=True, check=True)
    except Exception as exc:
        print("SEAT_PANELS_FAIL", type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
