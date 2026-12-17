#!/usr/bin/env python3
"""Seat panel (Arthur 2026-11-18 08:34 method, 10:04 GO, 10:08 diffuse + cry channel).

Every seat has a panel spliced from GLOBAL + CLUSTER + LOCAL layers:
  Harness/WORKTIME/DEFAULT.json            GLOBAL  (every seat)
  Harness/WORKTIME/CLUSTER-<kind>.json     CLUSTER (Heron / Goose / Agent; optional)
  Harness/WORKTIME/<seat>.json             LOCAL   (head_add / tail_add / disable)
LOCAL may add items or tighten; it may NOT disable a GLOBAL item (ignored, reported).

  panel.py head  --seat X   snapshot: every open item is tagged PRE (existed before worktime)
  panel.py tail  --seat X   RELEASE only if every PRE item is DONE or RESIDUAL;
                            new items arriving during worktime are counted; at the threshold
                            (3 new items, or any Arthur letter) the panel loops back to head
                            automatically (max 3 loops; after that new items carry to next round)
  panel.py peek  --seat X   read-only tail verdict for reviewers (no head, no release)
  panel.py show  --seat X   print the compiled panel (layers + items + last state)
  panel.py cry   --seat X --msg "..."   one-key reverse to PO-Heron with the panel snapshot
  panel.py reconcile-head-error --seat X --expected-head-sha256 SHA
      --withdrawal-receipt FILE --producer-thread ZIP --custody-receipt FILE
    Qualifies one producer-withdrawn manifest defect using preserved original
    bytes, unchanged non-manifest members and native corrected custody. The
    original PRE/cutoff/manual/loop and errors remain verbatim; an exact-SHA
    preimage and separate resolution are written under the existing state lock.
    Fresh/current errors are never waived. A changed head must be re-read.
Item states: OPEN / DONE / RESIDUAL (delegated:<seat> or blocked:<who>) / UNVERIFIED (source down).
Exit codes: 0 RELEASE, 1 BLOCKED, 2 LOOP_TO_HEAD, 3 UNVERIFIED.
"""
import argparse, fcntl, hashlib, json, os, re, subprocess, sys, tempfile, threading, time, zipfile
from datetime import datetime
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
sys.path.insert(0, str(WORK / ".bh/scripts/po"))
import worktime as wt  # reuse inbox(), cards(), ledger_dispositions(), kind_of()
import root_return_gate
from panel_alerts import PAUSED_PEER, peer_paused, ssh_peer

FLOW_DIR = wt.FLOW_DIR
STATE = Path.home() / ".local/state/bh/panel"
NEW_THRESHOLD = 3
MAX_LOOPS = 3
ARTHUR = re.compile(r"(?i)arthur")


def _load(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def compile_panel(seat):
    kind = wt.kind_of(seat)
    g = _load(FLOW_DIR / "DEFAULT.json")
    c = _load(FLOW_DIR / f"CLUSTER-{kind}.json")
    l = _load(FLOW_DIR / f"{seat}.json")
    gids = {x["id"] for ph in ("head", "tail") for x in g.get(ph, [])}
    off = set(l.get("disable") or []) | set(c.get("disable") or [])
    refused = sorted(off & gids)
    off -= gids
    items = []
    for layer, doc in (("GLOBAL", g), ("CLUSTER", c), ("LOCAL", l)):
        for ph in ("head", "tail"):
            src = doc.get(ph, []) if layer == "GLOBAL" else doc.get(ph + "_add", [])
            for x in src:
                if x.get("id") in off:
                    continue
                items.append(dict(x, layer=layer, phase=ph))
    return {"seat": seat, "kind": kind, "items": items, "refused_disable": refused,
            "layers": {"GLOBAL": str(FLOW_DIR / "DEFAULT.json"),
                       "CLUSTER": str(FLOW_DIR / f"CLUSTER-{kind}.json") if (FLOW_DIR / f"CLUSTER-{kind}.json").is_file() else None,
                       "LOCAL": str(FLOW_DIR / f"{seat}.json") if (FLOW_DIR / f"{seat}.json").is_file() else None}}
def _layer_items(doc, layer, phases):
    items = []
    for phase, key in phases:
        for item in doc.get(key, []):
            items.append(dict(item, layer=layer, phase=phase, hard=bool(item.get("check"))))
    return items


def template_panel():
    """Read the unselected three-layer template without choosing a cluster or LOCAL seat."""
    default_path = FLOW_DIR / "DEFAULT.json"
    if not default_path.is_file():
        raise FileNotFoundError(default_path)
    default = _load(default_path)
    layers = {
        "GLOBAL": {"state": "OK", "source": str(default_path),
                   "items": _layer_items(default, "GLOBAL", (("head", "head"), ("tail", "tail")))},
        "CLUSTER": {},
        "LOCAL": {"state": "NOT_SELECTED", "source": str(FLOW_DIR / "<seat>.json"), "items": []},
    }
    for kind in ("Heron", "Goose", "Agent", "Finch"):  # r1714
        path = FLOW_DIR / f"CLUSTER-{kind}.json"
        if not path.is_file():
            layers["CLUSTER"][kind] = {"state": "MISSING", "source": str(path), "items": []}
            continue
        doc = _load(path)
        layers["CLUSTER"][kind] = {
            "state": "OK", "source": str(path),
            "items": _layer_items(doc, f"CLUSTER-{kind}",
                                  (("head", "head_add"), ("tail", "tail_add"))),
        }
    return {"mode": "template", "layers": layers}


def read_pr_ledger(seat):
    path = WORK / "Obsidian/BH/agent" / seat / "PR.md"
    if not path.is_file():
        return {"state": "MISSING", "source": str(path)}
    rows, header = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else None
        if not cells:
            continue
        if cells[0] == "編號":
            header = cells
            continue
        if header and re.fullmatch(r"(?:[A-Za-z]+-?)?(?:P&R|PRR)-[A-Za-z0-9-]*\d+", cells[0]) and len(cells) >= len(header):
            rows.append(dict(zip(header, cells)))
    opened = [row for row in rows if not re.match(r"(?i)\s*(已解|已結|closed|resolved|done|healed)", row.get("狀態", ""))]  # r1687：closed／resolved／done 也算結
    return {"state": "OK", "source": str(path), "open": len(opened), "total": len(rows),
            "rows": opened[:20]}



def _node_id():
    import socket
    return socket.gethostname() + ":" + os.path.realpath(WORK)


# Arthur 2026-11-20 21:40「現在每席都有自己散落的筆記  我要每個llm都有自己的筆記處  並且要累積自己的P&R 持續處理掉」(R131L125).
# Every seat keeps one notes home Obsidian.BH:agent/<seat>/ with PR.md as its P&R ledger; head lists the open rows.
def pr_ledger(seat):
    ledger = read_pr_ledger(seat)
    if ledger["state"] != "OK":
        print("PNR_LEDGER MISSING", f"Obsidian.BH:agent/{seat}/PR.md", "（R131L125：建立本席的 P&R 帳）")
        return None
    print("PNR_LEDGER", json.dumps({"seat": seat, "open": ledger["open"], "total": ledger["total"]}, ensure_ascii=False))
    for row in ledger["rows"]:
        print("PNR_OPEN", row.get("編號"), "｜", row.get("問題", "")[:70], "｜誰能解：", row.get("誰能解", ""), "｜", row.get("狀態", "")[:40])
    return {"open": ledger["open"], "total": ledger["total"]}


def _state_path(seat):
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE / f"{seat}.json"


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# Arthur 2026-11-20 19:31「你的panel要幫你做這件事啊 ... 然後panel本身要跟機器解藕」.
# The inbox is the union over every node: letters a peer has but this node lacks
# (not in root, read/ or History/) are copied in, so they surface as new items here.
# An unreachable peer is reported, never blocking: the panel must run on any node.
PEERS_FILE = Path.home() / ".config/bh/panel-peers.json"
DEFAULT_PEERS = {"node-a": "~/Work",
                 "node-b": "<WORK_ROOT>",
                 "node-c": "<WORK_ROOT>"}


def _peers():
    try:
        peers = json.loads(PEERS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        peers = DEFAULT_PEERS
    local_roots = {os.path.abspath(WORK), os.path.realpath(WORK)}
    # Peer paths are remote configuration values, not local filesystem probes.
    return {alias: root for alias, root in peers.items() if os.path.abspath(root) not in local_roots}


def _ssh(alias, command, timeout):
    return ssh_peer(alias, command, timeout, root=_peers().get(alias))


READ_ONLY = False  # peek never writes, so it never pulls
READ_ONLY_LOCK = threading.RLock()


def pull_peer_letters(seat):
    import shlex
    peers = _peers()
    paused = sorted(alias for alias, root in peers.items() if peer_paused(alias, root))
    report = {"pulled": [], "unreachable": list(paused), "errors": [], "paused": paused}
    if READ_ONLY:
        return dict(report, skipped="read_only")
    kind = wt.kind_of(seat)
    root = WORK / ".bh/Thread" / kind / seat
    if not root.is_dir():
        return report
    # Native consume archives as History/<source_sha256>/<filename>.zip (Librarian-Goose C61 R031
    # 2026-11-21 16:24: same-SHA consumed letters were re-pulled from node-b). PO-Heron r1358.
    # Owl 2026-11-21 18:23 acp cry: an unreadable History entry (EACCES on stat) crashed head.
    # Unreadable entries are skipped and reported as unverified, never treated as healthy. PO-Heron r1360.
    def _archive_names(folder):
        try:
            if not folder.is_dir():
                return set()
            entries = list(folder.iterdir())
        except OSError as exc:
            report.setdefault("unverified", []).append(f"{folder.name}:{type(exc).__name__}")
            return set()
        names = {p.name for p in entries}
        for d in entries:
            try:
                if d.is_dir():
                    names.update(q.name for q in d.glob("*.zip"))
            except OSError as exc:
                report.setdefault("unverified", []).append(f"{folder.name}/{d.name}:{type(exc).__name__}")
        return names
    known = ({p.name for p in root.iterdir()} | _archive_names(root / "read")
             | _archive_names(root / "History") | _archive_names(root / "machine"))
    # Pass 1: list every reachable peer's inbox root and its archive (read/, History/).
    # A letter archived on ANY reachable node is never pulled back, so a lagging node
    # cannot resurrect a letter another node already dispositioned.
    roots, archived = {}, set()
    for alias, peer_root in sorted(peers.items()):
        if alias in paused:
            continue
        remote = f"{peer_root}/.bh/Thread/{kind}/{seat}"
        try:
            listing = _ssh(alias, f"cd {shlex.quote(remote)} 2>/dev/null || exit 44; ls -1 || exit 45; echo '<<ARCHIVE>>'; "
                                  "find History read -mindepth 1 -maxdepth 2 -name '*.zip' -printf '%f\\n' 2>/dev/null; ls -1 read 2>/dev/null", 25)
        except subprocess.TimeoutExpired:
            report["unreachable"].append(alias); continue
        if listing.returncode:
            report["unreachable"].append(alias)
            if listing.stderr == PAUSED_PEER:
                paused.append(alias)
            continue
        head_part, marker, archive_part = listing.stdout.decode("utf-8", "replace").partition("<<ARCHIVE>>")
        if not marker:
            report["unreachable"].append(alias)
            continue
        roots[alias] = (remote, [n for n in head_part.split("\n") if n.endswith(".zip")])
        archived.update(n for n in archive_part.split("\n") if n.endswith(".zip"))
    # Archive anywhere -> archived everywhere (Arthur 2026-11-21 15:27「panel對象是整個bh網 所以之前那種只看一台機器thread
    # 其它都沒看到的問題也不該再出現」; WB 讀 node-b 時 PO-Heron 還顯示 214 封，因為只在 node-a 歸檔). PO-Heron r1354.
    local_archived = _archive_names(root / "read") | _archive_names(root / "History")
    report["archived_on_peer"], report["archived_here"] = [], []
    for alias, (remote, names) in sorted(roots.items()):
        move = [n for n in names if n in local_archived and not n.startswith(".") and "/" not in n]
        for i in range(0, len(move), 50):
            chunk = move[i:i + 50]
            try:
                r = _ssh(alias, f"cd {shlex.quote(remote)} && mkdir -p read && mv -n -- "
                         + " ".join(shlex.quote(n) for n in chunk) + " read/", 60)
                if r.returncode == 0:
                    report["archived_on_peer"] += [f"{alias}:{n}" for n in chunk]
                else:
                    report["errors"].append(f"{alias}:archive rc={r.returncode}")
            except subprocess.TimeoutExpired:
                report["errors"].append(f"{alias}:archive timeout")
        roots[alias] = (remote, [n for n in names if n not in local_archived])
    if archived:
        (root / "read").mkdir(exist_ok=True)
        for q in list(root.iterdir()):
            if q.is_file() and q.name.endswith(".zip") and q.name in archived and q.name not in local_archived:
                os.replace(q, root / "read" / q.name)
                report["archived_here"].append(q.name)
    # Pass 2: copy what some peer still holds unarchived and this node has nowhere.
    for alias, (remote, names) in sorted(roots.items()):
        for name in names:
            if name.startswith(".") or "/" in name or name in known or name in archived:
                continue
            temporary = root / f".peer-{alias}-{name}.part"
            try:
                fetched = _ssh(alias, "cat -- " + shlex.quote(f"{remote}/{name}"), 120)
                if fetched.returncode != 0 or not fetched.stdout:
                    raise ValueError(f"rc={fetched.returncode}")
                zipfile.ZipFile(__import__("io").BytesIO(fetched.stdout)).testzip()
                temporary.write_bytes(fetched.stdout)
                os.replace(temporary, root / name)
                known.add(name)
                report["pulled"].append(f"{alias}:{name}")
            except Exception as exc:
                report["errors"].append(f"{alias}:{name}:{str(exc)[:80]}")
            finally:
                if temporary.exists():
                    temporary.unlink()
    # The ledger travels with the letters: dispositions recorded on another node
    # (Plan/ROUNDS/*.jsonl, write-once per round) are copied in when missing here,
    # otherwise a lagging node reopens letters that were already handled.
    rounds = root / "Plan" / "ROUNDS"
    if rounds.is_dir():
        have = {p.name for p in rounds.iterdir()}
        for alias, (remote, _) in sorted(roots.items()):
            try:
                listing = _ssh(alias, "ls -1 " + shlex.quote(remote + "/Plan/ROUNDS") + " 2>/dev/null", 25)
            except subprocess.TimeoutExpired:
                continue
            for name in listing.stdout.decode("utf-8", "replace").split("\n"):
                if not name.endswith(".jsonl") or "/" in name or name.startswith(".") or name in have:
                    continue
                temporary = rounds / f".peer-{alias}-{name}.part"
                try:
                    fetched = _ssh(alias, "cat -- " + shlex.quote(f"{remote}/Plan/ROUNDS/{name}"), 60)
                    if fetched.returncode != 0:
                        raise ValueError(f"rc={fetched.returncode}")
                    temporary.write_bytes(fetched.stdout)
                    # Keep the peer's mtime: the ledger is read by mtime window, and a
                    # copied old round must not count as written during this round.
                    stamp = _ssh(alias, "stat -c %Y -- " + shlex.quote(f"{remote}/Plan/ROUNDS/{name}"), 25)
                    if stamp.returncode == 0 and stamp.stdout.strip().isdigit():
                        mtime = int(stamp.stdout.strip())
                        os.utime(temporary, (mtime, mtime))
                    os.replace(temporary, rounds / name)
                    have.add(name)
                    report.setdefault("ledgers", []).append(f"{alias}:{name}")
                except Exception as exc:
                    report["errors"].append(f"{alias}:ROUNDS/{name}:{str(exc)[:80]}")
                finally:
                    if temporary.exists():
                        temporary.unlink()
    for row in report.get("ledgers", []):
        print("PEER_LEDGER_PULLED", row)
    for row in report["pulled"]:
        print("PEER_PULLED", row)
    for alias in report["unreachable"]:
        reason = PAUSED_PEER.decode("ascii") if alias in paused else "UNVERIFIED"
        print("PEER_UNREACHABLE", alias, reason, "（這台的信本輪看不到；不擋本機放行）")
    for row in report["errors"]:
        print("PEER_PULL_ERROR", row)
    return report


def snapshot(seat, previous=None, *, local_only=False):
    try:
        cards = wt.cards(seat)
        cards_ok = True
    except Exception as exc:  # Source failures are UNVERIFIED, never silently empty.
        cards = getattr(exc, "partial_cards", [])
        cards_ok = str(exc)[:120] if isinstance(exc, wt.LocalCardSourceError) else type(exc).__name__
    try:
        watch = wt.arthur_watch(seat)
    except Exception as exc:
        watch = {}
        if cards_ok is True:
            cards_ok = type(exc).__name__
    for row in getattr(wt, "SKIPPED_FOREIGN_CARDS", []):
        print("CARD_SKIPPED_FOREIGN", json.dumps(row, ensure_ascii=False), "（別席的卡格式不合，已略過，不擋本席）")
    peers = ({"pulled": [], "unreachable": sorted(_peers()), "errors": [],
              "skipped": "desktop_local"} if local_only else pull_peer_letters(seat))
    if not READ_ONLY and not local_only:
        from panel_inbox import route_root
        kind = wt.kind_of(seat)
        route_root(WORK / '.bh/Thread' / kind / seat, kind, seat)
    frontier = wt.inbox(seat, frontier=True, previous=previous)
    card_rows = []
    for card in cards:
        row = {"id": card["id"], "title": card["title"], "lane": card["lane"]}
        for key in ("owner", "category", "source", "annotations"):
            if key in card:
                row[key] = card[key]
        card_rows.append(row)
    return {"letters": [e["name"] for e in frontier["entries"]], "inbox_frontier": frontier,
            "cards": card_rows, "cards_ok": cards_ok, "watch": watch, "peers": peers}


def _is_local_card(card):
    return wt.is_local_card(card)


def _report_local_card(card, annotations=None):
    print("OBSIDIAN_CARD", json.dumps({key: card.get(key) for key in ("id", "title", "owner", "lane", "category")},
                                      ensure_ascii=False))
    marks = (card.get("annotations") or []) if annotations is None else annotations
    for mark in marks:
        print("OBSIDIAN_ANNOTATION", json.dumps({
            "card_id": card["id"], "source": mark.get("source"), "kind": mark.get("kind"),
            "line_start": mark.get("line_start"), "line_end": mark.get("line_end"),
            "digest": mark.get("digest"), "text": mark.get("text"),
        }, ensure_ascii=False))
def _report_local_changes(changes):
    for change in changes:
        card = change["card"]
        print("OBSIDIAN_CARD_CHANGE", json.dumps({
            "event": change["event"], "id": card.get("id"), "title": card.get("title"),
            "from_lane": change.get("from_lane"), "lane": card.get("lane"),
            "fields_changed": change.get("fields_changed", []),
        }, ensure_ascii=False))
        if change["event"] != "left_actionable_lanes":
            added = change.get("annotations_added") or []
            _report_local_card(card, None if change.get("fields_changed") or change["event"] == "new_card" else added)


def _hook(name, argv, **kw):
    """panel 收尾的掛勾：失敗不擋 panel，但要留紀錄、印一行（Finch R1327：head 成功不能證明掛勾有跑）。"""
    kw.setdefault("capture_output", True)
    try:
        r = subprocess.run(argv, **kw)
        rc, err = r.returncode, (r.stderr or b"")[-300:].decode("utf-8", "replace") if r.returncode else ""
    except Exception as e:
        rc, err = None, f"{type(e).__name__}: {e}"[:300]
    if rc != 0:
        print(f"PANEL_HOOK_FAIL {name} rc={rc} {err.strip()[:160]}")
        try:
            with open(WORK / ".bh/state/panel-hooks.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "hook": name, "rc": rc, "err": err}, ensure_ascii=False) + "\n")
        except OSError:
            pass


def _pages_brief(seat):
    """head 最後印本席的 sticky note 與釘選（各最多 10 行）。資料在 BH 資料庫 public.bh_panel_items，
    介面 .bh/scripts/study/bh_pages.py brief。失敗不擋 panel，只印一行（PO-Heron r929、Arthur 2026-11-23）。"""
    try:
        r = subprocess.run([sys.executable, str(WORK / ".bh/scripts/study/bh_pages.py"), "brief", "--seat", seat],
                           capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            print(f"PANEL_HOOK_FAIL pages_brief rc={r.returncode} {(r.stderr or r.stdout).strip()[-160:]}")
            return
        for ln in r.stdout.splitlines()[:22]:
            if ln.startswith(("PANEL_STICKY", "PANEL_PIN")):
                print(ln)
    except Exception as e:
        print(f"PANEL_HOOK_FAIL pages_brief {type(e).__name__}: {str(e)[:160]}")


def _personal_view(seat):
    # Read the seat layout as display text only. Never execute links or instructions.
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]+", seat):
        return
    root = WORK / "Obsidian/Main/human/cold"
    try:
        with (root / "席位工作台" / (seat + ".md")).open(encoding="utf-8") as f:
            layout = f.read(2048)
        with (root / "panels" / (seat + ".md")).open(encoding="utf-8") as f:
            snapshot = f.read(12288)
        print("PANEL_VIEW", seat, "上次快照，當次狀態以 head 為準")
        for line in layout.splitlines():
            m = re.fullmatch(r"!\[\[human/cold/panels/" + re.escape(seat) + r"#(共用|基礎|我想看的)\]\]", line.strip())
            if m:
                section = snapshot.partition("\n## " + m[1] + "\n")[2].split("\n## ", 1)[0]
                print(m[1], section.strip()[:420] or "無讀數")
            elif line.startswith("- "):
                print("PANEL_NOTE", line[:150])
    except (OSError, UnicodeError):
        print("PANEL_VIEW_UNAVAILABLE", seat)


def _board(seat):
    # Local head/release state may only refresh the corresponding seat page.
    _hook("panel-board.py", [sys.executable, str(WORK / ".bh/scripts/po/panel-board.py"), "--seat", seat], capture_output=True, timeout=60)
    # Arthur 2026-11-21 21:41 hot 卡隨欄位進出 hot／processing；hot-mover.py itself skips off-node-a.
    _hook("hot-mover.py", [sys.executable, str(WORK / ".bh/scripts/po/hot-mover.py")], capture_output=True, timeout=30)
    # Reading a seat panel checks the selected local revision. Peer publishing belongs to the publisher.
    _hook("harness-guard-local-only", [sys.executable, str(WORK / ".bh/scripts/po/harness-guard.py"), "--local-only"], capture_output=True, timeout=30)
    # Arthur 2026-11-21 21:06 cold 總覽 panel; cold-panel.py itself skips off-node-a and within 5 minutes.
    _hook("cold-panel.py", [sys.executable, str(WORK / ".bh/scripts/po/cold-panel.py")], capture_output=True, timeout=60)


def _letter_disposition(entry, disp, *, allow_file=False):
    value = disp.get("sha256:" + entry["source_sha256"])
    if value is None and allow_file:
        value = disp.get("file:" + entry["name"])
    return (value or "").split(":")[0]

def _save_state(seat, state, *, expected_sha256=None, before_replace=None):
    path = _state_path(seat)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = path.read_bytes() if path.exists() else b""
        if before_replace is not None:
            before_replace(original)
        if expected_sha256 is not None:
            if hashlib.sha256(original).hexdigest() != expected_sha256:
                raise ValueError("HEAD_CHANGED")
            backup = path.with_name(f"{seat}.pre-frontier-{expected_sha256}.json")
            if backup.exists():
                if backup.read_bytes() != original:
                    raise ValueError("HEAD_PREIMAGE_CONFLICT")
            else:
                with backup.open("xb") as stream:
                    stream.write(original)
                    stream.flush()
                    os.fsync(stream.fileno())
        fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False, indent=1)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def migrate_head(seat, expected_sha256):
    """Explicit same-boot local-head data migration; never resets the round."""
    try:
        path = _state_path(seat)
        original = path.read_bytes()
        if hashlib.sha256(original).hexdigest() != expected_sha256:
            raise ValueError("HEAD_CHANGED")
        state = json.loads(original)
        if state.get("seat") != seat or "inbox_frontier" in state["pre"]:
            raise ValueError("HEAD_NOT_LEGACY")
        epoch = state["head_epoch"]
        now = time.time()
        boot = now - time.clock_gettime(time.CLOCK_BOOTTIME)
        if not boot <= epoch <= now or now - epoch > 6 * 3600:
            raise ValueError("HEAD_NOT_CURRENT_BOOT")
        root = WORK / ".bh/Thread" / wt.kind_of(seat) / seat
        if root.stat().st_dev != path.stat().st_dev:
            raise ValueError("HEAD_NOT_LOCAL_FILESYSTEM")
        names = set(state["pre"]["letters"])
        if any(Path(name).name != name or name in ("", ".", "..") for name in names):
            raise ValueError("HEAD_LETTER_NAME_INVALID")
        # Only unchanged local read inodes strictly older than the original head
        # can be historical. Restoring mtime cannot backdate ctime. PRE names are
        # never excluded, including originals now in read.
        baseline = {}
        read = root / "read"
        if read.is_symlink():
            raise ValueError("READ_NOT_DIRECTORY")
        if read.exists():
            for source in read.iterdir():
                if source.name.startswith(".") or source.name in wt.KEEP or source.is_dir():
                    continue
                seal = wt._file_seal(source)
                if source.name not in names and max(seal[3:]) < int(epoch * 1_000_000_000):
                    baseline["read/" + source.name] = seal
        frontier = wt.inbox(seat, frontier=True, previous={
            "historical_read": baseline, "entries": [], "resolved_read": []})
        if frontier["errors"]:
            raise ValueError(";".join(frontier["errors"]))
        entries = [entry for entry in frontier["entries"] if entry["name"] in names]
        found = {entry["name"] for entry in entries}
        dispositions = wt.ledger_dispositions(seat, epoch - 60)
        for name in sorted(names - found):
            # A previously consumed PRE must retain native identity and an actual
            # disposition; absence or filename-only attestation is not custody.
            source = root / "History" / name
            entry = wt._letter_identity(source, wt.kind_of(seat), seat)
            if _letter_disposition(entry, dispositions) not in ("done", "delegated", "blocked"):
                raise ValueError("HEAD_PRE_CUSTODY_UNATTESTED:" + name)
            entry["locations"] = ["History/" + name]
            entries.append(entry)
        frontier["entries"] = entries
        state["pre"]["inbox_frontier"] = frontier
        state["frontier_migration"] = {
            "schema": "bh/panel-head-migration/v1", "original_sha256": expected_sha256,
            "at": _now(), "historical_basis": "same-boot-local-inode-mtime-and-ctime-before-original-head"}
        _save_state(seat, state, expected_sha256=expected_sha256)
        print("PANEL HEAD_MIGRATED", expected_sha256)
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("PANEL MIGRATION UNVERIFIED", str(exc))
        return 3


def reconcile_head_error(seat, expected_sha256, withdrawal_path, producer_path, custody_path):
    """Qualify one withdrawn manifest defect without rewriting the original PRE."""
    try:
        path = _state_path(seat)
        original = path.read_bytes()
        if hashlib.sha256(original).hexdigest() != expected_sha256:
            raise ValueError("HEAD_CHANGED")
        state = json.loads(original)
        if state.get("seat") != seat or "inbox_frontier" not in state["pre"]:
            raise ValueError("HEAD_FRONTIER_REQUIRED")
        epoch, current_time = state["head_epoch"], time.time()
        if not current_time - time.clock_gettime(time.CLOCK_BOOTTIME) <= epoch <= current_time:
            raise ValueError("HEAD_NOT_CURRENT_BOOT")
        if current_time - epoch > 6 * 3600:
            raise ValueError("HEAD_STALE")
        kind = wt.kind_of(seat)
        root = WORK / ".bh/Thread" / kind / seat
        seals = {}

        def local_file(value):
            source = Path(value).absolute()
            source.relative_to(root)
            for parent in (source, *source.parents):
                if parent.is_symlink():
                    raise ValueError("CUSTODY_SYMLINK")
                if parent == root:
                    break
            seals[source] = wt._file_seal(source)
            return source

        withdrawal_path, producer_path, custody_path = (
            local_file(value) for value in (withdrawal_path, producer_path, custody_path))
        withdrawal, custody = _load(withdrawal_path), _load(custody_path)
        if (withdrawal.get("schema") != "bh/recipient-carrier-withdrawal/v1"
                or withdrawal.get("consumer") != seat
                or withdrawal.get("disposition") != "WITHDRAWN_DEFECTIVE_CARRIER_SUPERSEDED"
                or withdrawal.get("original_is_valid_archive") is not False):
            raise ValueError("WITHDRAWAL_UNCONFIRMED")
        bad = local_file(withdrawal["withdrawn_path"])
        if bad.is_relative_to(root / "History"):
            raise ValueError("DEFECTIVE_CARRIER_IS_NOT_VALID_HISTORY")
        bad_sha = hashlib.sha256(bad.read_bytes()).hexdigest()
        if bad_sha != withdrawal["source_sha256"] or bad_sha != withdrawal["withdrawn_sha256"]:
            raise ValueError("WITHDRAWN_PREIMAGE_CHANGED")
        try:
            wt._thread_motor().validate_zip(bad, kind, seat)
        except ValueError as exc:
            if str(exc) != "THREAD_MANIFEST_MEMBER_INVALID":
                raise ValueError("ORIGINAL_DEFECT_NOT_MATCHED") from exc
        else:
            raise ValueError("ORIGINAL_DEFECT_NOT_REPRODUCED")
        origin = Path(withdrawal["source_path"])
        if origin.parent not in (root, root / "read"):
            raise ValueError("ORIGINAL_INBOX_PATH_INVALID")
        location = origin.relative_to(root).as_posix()
        error = location + ":THREAD_MANIFEST_MEMBER_INVALID"
        if error not in state["pre"]["inbox_frontier"]["errors"]:
            raise ValueError("HEAD_ERROR_NOT_MATCHED")
        corrected = local_file(custody["path"])
        if (custody.get("state") not in ("PROCESSING", "ARCHIVED")
                or corrected.parent != root / ("History" if custody["state"] == "ARCHIVED" else "read")
                or corrected.name != origin.name):
            raise ValueError("CORRECTED_NATIVE_CUSTODY_REQUIRED")
        entry = wt._letter_identity(corrected, kind, seat)
        checksum, mid = entry["source_sha256"], entry["message_id"]
        if (checksum != withdrawal["corrected_zip_sha256"] or checksum != custody["sha256"]
                or mid != withdrawal["message_id"] or mid != custody["message_id"]):
            raise ValueError("CORRECTED_IDENTITY_MISMATCH")
        evidence_path = local_file(custody["evidence"])
        evidence = _load(evidence_path)
        archived = custody["state"] == "ARCHIVED"
        if (evidence.get("schema") != ("bh/agent-thread-consumption-receipt/v1" if archived
                                     else "bh/agent-thread-processing-receipt/v1")
                or evidence.get("consumer") != seat or evidence.get("target") != seat
                or evidence.get("source_sha256") != checksum or evidence.get("message_id") != mid
                or evidence.get("manifest", {}).get("verification") != "PASS"
                or Path(evidence.get("source", "")).parent not in (root, root / "read")
                or Path(evidence.get("source", "")).name != origin.name
                or (archived and not str(evidence.get("disposition", "")).startswith("CONSUMED"))
                or (not archived and not evidence.get("wpt_id"))):
            raise ValueError("NATIVE_ADOPTION_EVIDENCE_INVALID")
        producer, producer_sha, _ = wt._thread_motor().validate_zip(producer_path, kind, seat)
        if (producer_sha != withdrawal["producer_receipt_zip_sha256"]
                or producer["message_id"] != withdrawal["producer_receipt_mid"]
                or producer.get("sender") != entry["sender"]):
            raise ValueError("PRODUCER_RECEIPT_IDENTITY_MISMATCH")
        dispositions = []
        with zipfile.ZipFile(producer_path) as archive:
            for member in archive.infolist():
                if member.filename.endswith(".json") and member.file_size <= 65536:
                    document = json.loads(archive.read(member))
                    if isinstance(document, dict) and document.get("schema") == "bh/teal-carrier-custody-disposition/v1":
                        dispositions.append(document)
        matches = [doc for doc in dispositions
                   if doc.get("producer") == producer["sender"] and doc.get("recipient") == seat
                   and doc.get("message_id") == mid and doc.get("original", {}).get("zip_sha256") == bad_sha
                   and doc.get("original", {}).get("leaf") == origin.name
                   and doc.get("superseded_by", {}).get("zip_sha256") == checksum
                   and doc.get("disposition") == withdrawal["disposition"]
                   and doc.get("original_is_valid_archive") is False]
        if len(matches) != 1:
            raise ValueError("PRODUCER_WITHDRAWAL_NOT_BOUND")
        with zipfile.ZipFile(bad) as before, zipfile.ZipFile(corrected) as after:
            names = before.namelist()
            if (len(names) != len(set(names)) or set(names) != set(after.namelist())
                    or before.testzip() is not None):
                raise ValueError("ORIGINAL_CARRIER_MEMBERS_INVALID")
            if any(before.read(name) != after.read(name) for name in names if name != "MANIFEST.json"):
                raise ValueError("CORRECTION_CHANGED_SEMANTICS")
        entry["locations"] = [corrected.relative_to(root).as_posix()]
        record = {"schema": "bh/panel-head-error-reconciliation/v1", "error": error,
                  "original_head_sha256": expected_sha256, "original_source_sha256": bad_sha,
                  "producer_thread_sha256": producer_sha, "corrected_entry": entry,
                  "withdrawal": str(withdrawal_path), "custody": str(custody_path), "at": _now()}
        records = state.setdefault("head_error_reconciliations", [])
        if any(row["error"] == error for row in records):
            raise ValueError("HEAD_ERROR_ALREADY_RECONCILED")
        records.append(record)
        if any(wt._file_seal(source) != seal for source, seal in seals.items()):
            raise ValueError("CUSTODY_CHANGED_DURING_RECONCILIATION")
        _save_state(seat, state, expected_sha256=expected_sha256)
        print("PANEL HEAD_ERROR_RECONCILED", error)
        return 0
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print("PANEL RECONCILIATION UNVERIFIED", str(exc))
        return 3



# Arthur 2026-11-21 15:27「大家的panel你都做好了嗎? 然後你要讓大家看panel喔」: PO head lists every registered
# seat's last panel RELEASE across all nodes, so a seat that stopped running its panel shows up. PO-Heron r1354.
def panel_liveness(stale_hours=24, report=None, *, local_only=False):
    last = {}
    def take(text):
        for line in text.splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[0].isdigit() and parts[1].endswith(".release.json"):
                seat = os.path.basename(parts[1])[:-len(".release.json")]
                last[seat] = max(last.get(seat, 0), int(parts[0]))
    for f in STATE.glob("*.release.json"):
        take(f"{int(f.stat().st_mtime)} {f}")
    unreachable = []
    for alias in sorted(_peers()):
        if local_only:
            unreachable.append(alias)
            continue
        try:
            r = _ssh(alias, "for f in $HOME/.local/state/bh/panel/*.release.json; do [ -e \"$f\" ] && echo \"$(stat -c %Y \"$f\") $f\"; done; true", 25)
            if r.returncode:
                unreachable.append(alias); continue
            take(r.stdout.decode("utf-8", "replace"))
        except subprocess.TimeoutExpired:
            unreachable.append(alias)
    registry_error = None
    try:
        reg = json.loads((WORK / "Obsidian/BH/Harness/REGISTRY/CURRENT-SEATS.json").read_text(encoding="utf-8"))
        seats = [x for k in ("Agent", "Goose", "Heron", "Finch") for x in reg.get(k, [])]  # r1714
    except (OSError, ValueError) as exc:
        seats = sorted(last)
        registry_error = f"{type(exc).__name__}: {exc}"
    now = time.time(); rows = []
    for seat in seats:
        t = last.get(seat)
        age = None if t is None else round((now - t) / 3600, 1)
        if unreachable and (t is None or age > stale_hours):
            state = "UNVERIFIED"
        else:
            state = "NEVER" if t is None else ("STALE" if age > stale_hours else "OK")
        rows.append({"seat": seat, "state": state, "last": None if t is None else time.strftime("%m-%d %H:%M", time.localtime(t)), "age_h": age})
        if state != "OK":
            print("PANEL_LIVENESS", state, seat, "" if t is None else time.strftime("%m-%d %H:%M", time.localtime(t)))
    summary = {key: sum(1 for row in rows if row["state"] == key) for key in ("OK", "STALE", "NEVER", "UNVERIFIED")}
    summary["unreachable"] = unreachable
    if report is not None:
        report.update({"rows": rows, "summary": summary, "registry_error": registry_error})
    print("PANEL_LIVENESS_SUMMARY", json.dumps(summary, ensure_ascii=False))
    return rows


def _cluster_of_seat(seat):
    for _c in ("Heron", "Goose", "Agent", "Finch", "Wren"):
        if (WORK / ".bh/Thread" / _c / seat).is_dir():
            return _c
    return "Heron"


def head(seat, loop=0, carried=None, *, desktop_turn=None, before_replace=None):
    local = desktop_turn is not None
    p = compile_panel(seat)
    _personal_view(seat)
    # PO-Heron r1692（GLOBAL R131L196 現狀協議；Arthur 2026-12-07 11:59 report卷 statenow3「drift:那這件\"現在狀態\"有接入BH嗎? 會被用嗎? harness是不是要改?」）：
    # 每次 head 都從正本產生一次現狀快照（Plan/STATE/），印快照檔名與「9 矛盾」各行，席位用它取代摘要裡的待辦。
    try:
        import subprocess as _sp
        _r = _sp.run([sys.executable, str(Path(__file__).with_name("state-now.py")), "--seat", seat, "--no-net"], capture_output=True, text=True, timeout=90)
        _conf = [l for l in _r.stdout.splitlines() if "【矛盾】" in l]
        _snap = sorted((WORK / ".bh/Thread" / _cluster_of_seat(seat) / seat / "Plan/STATE").glob("*.json"))[-1:] if (WORK / ".bh/Thread" / _cluster_of_seat(seat) / seat / "Plan/STATE").is_dir() else []
        print("STATE_NOW snapshot=%s 矛盾=%d（全文：python3 .bh/scripts/po/state-now.py --seat %s）" % (_snap[0].name if _snap else "無", len(_conf), seat))
        for _l in _conf[:15]:
            print("STATE_NOW_CONFLICT " + _l.lstrip("- ")[:220])
    except Exception as _e:
        print("STATE_NOW 讀不到：" + repr(_e)[:160])
    prior = _load(_state_path(seat))
    previous = prior.get("pre", {}).get("inbox_frontier")
    # Machine decoupling (Arthur 2026-11-20 19:31): the read/ baseline is keyed by
    # file seals (device/inode/ctime) that only mean something on the node that took
    # them. A head left by another node, or older than the stale limit, re-baselines
    # instead of validating every historical read letter against this node's tools.
    if previous is not None and (time.time() - review_epoch(prior) > 6 * 3600
                                 or prior.get("node") != _node_id()):
        print("PANEL REBASELINE：上一個 head 太舊或在別台機器上，read/ 以本台現況為基準重建")
        previous = None
    s = snapshot(seat, previous, local_only=True) if local else snapshot(seat, previous)
    s["pr_ledger"] = pr_ledger(seat)
    # R131L129 (Arthur 2026-11-21 21:06): target tree nodes auto-grouped into self / husk / Goose.
    try:
        import target_tree
        s["target_tree"] = target_tree.for_seat(seat)
        target_tree.print_panel(seat, s["target_tree"])
    except Exception as exc:
        print("TARGET_TREE UNVERIFIED:", type(exc).__name__, str(exc)[:160])
    if seat.startswith("PO-"):
        s["panel_liveness"] = panel_liveness(local_only=True) if local else panel_liveness()
    if previous is not None:
        disp = wt.ledger_dispositions(seat, prior["head_epoch"] - 60)
        known = {e["id"]: e for e in previous["entries"]}
        resolved = set(previous.get("resolved_read", []))
        for entry in s["inbox_frontier"]["entries"]:
            prior_entry = known.get(entry["id"])
            requires_source = (
                prior_entry.get("source_disposition_required", False) if prior_entry else
                any(location.startswith("read/") for location in entry["locations"])
            )
            if requires_source:
                entry["source_disposition_required"] = True
            allow_file = prior_entry is not None and not requires_source
            if _letter_disposition(prior_entry or entry, disp, allow_file=allow_file) in ("done", "delegated", "blocked"):
                resolved.add(entry["id"])
        s["inbox_frontier"]["resolved_read"] = sorted(resolved)
    # r1660 Arthur 12-03：感測器報警顯示在 llm 的 panel（只印在這裡，不寄信）
    try:
        import panel_alerts
        panel_alerts.WORK = WORK; panel_alerts.CFG = WORK / ".bh/config/panel-alert-sources.json"
        s["sensor_alerts"] = panel_alerts.collect(seat, {} if local else _peers())
        panel_alerts.print_panel(s["sensor_alerts"])
    except Exception as exc:
        print("PANEL_ALERTS UNVERIFIED:", type(exc).__name__, str(exc)[:160])
    # r1670 Arthur 12-03 20:16「你說得出H跟G各自醒了幾次 再什麼時候嗎？」：醒來帳今天的彙整
    try:
        import importlib.util as _ilu2
        _sp2 = _ilu2.spec_from_file_location("wake_log", WORK / ".bh/scripts/po/wake-log.py")
        _wl = _ilu2.module_from_spec(_sp2); _sp2.loader.exec_module(_wl)
        _wl.DIR = WORK / "Obsidian/BH/agent/wake-ledger"
        _wake_prior = prior.get("pre", {}).get("wake_observations")
        s["wake_observations"] = _wake_prior
        _wake_context = {}
        try:
            _cj = WORK / "Obsidian/BH/Harness/current.json"; import datetime as _dt
            _wake_context = {"current": json.loads(_cj.read_text(encoding="utf-8"))["revision"],
                             "released_at": _dt.datetime.fromtimestamp(_cj.stat().st_mtime).astimezone()}
        except (OSError, ValueError, KeyError):
            pass
        _ws, _ob, _wake_receipt = _wl.panel_snapshot(_wake_prior, **_wake_context)
        print("WAKE_LEDGER 今天 " + "；".join("%s %d" % (k, v["n"]) for k, v in _ws.items()) if _ws else "WAKE_LEDGER 今天還沒有紀錄")
        # Keep the existing retention operation. Only the display of duplicate observations is deduplicated.
        _wl.roll()
        for _k in ("GAP", "STALE", "DUP"):
            _x = [o for o in _ob if o["kind"] == _k]
            if _x:
                print("WAKE_" + _k, len(_x), "；".join(sorted({o["seat"] for o in _x}))[:200])
        s["wake_observations"] = _wake_receipt
    except Exception as exc:
        print("WAKE_LEDGER UNVERIFIED:", type(exc).__name__, str(exc)[:160])
    # r1662 Arthur 12-03：G-side 暫停期間全部標待審，審查席開工時看到要審哪些
    try:
        import importlib.util as _ilu
        _sp = _ilu.spec_from_file_location("review_queue", WORK / ".bh/scripts/po/review-queue.py")
        _rq = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_rq)
        _rq.LEDGER = WORK / "Obsidian/BH/agent/review-queue/G-PENDING.jsonl"
        s["review_pending"] = _rq.pending(seat)
        for _r in s["review_pending"]:
            print("REVIEW_PENDING", _r["id"], _r["kind"], _r["ref"], "｜", _r["summary"][:80], "（" + _r["writer"] + "）")
        if s["review_pending"]:
            print("REVIEW_PENDING 共", len(s["review_pending"]), "件；審完用 .bh/scripts/po/review-queue.py close")
    except Exception as exc:
        print("REVIEW_PENDING UNVERIFIED:", type(exc).__name__, str(exc)[:160])
    cur = json.loads((WORK / "Obsidian/BH/Harness/current.json").read_text(encoding="utf-8"))
    st = {"seat": seat, "node": _node_id(), "head_at": _now(), "head_epoch": time.time(), "loop": loop,
          "harness": cur.get("revision"), "pre": s, "carried": carried or [],
          "manual": [x["id"] for x in p["items"] if x.get("manual") and x["id"] != "return_lint"]}
    if local:
        st.update(desktop_turn=desktop_turn, scope="desktop_local")
        _save_state(seat, st, before_replace=before_replace)
        # The existing timer projects the new local head. No peer pull, routing,
        # database lookup or vault-wide publication inside the wake lock.
        return p, st
    _save_state(seat, st)
    # Local answer contents are shown with provenance; file time is not authorship.
    for w in s.get("watch", {}).values():
        for c in w["recent"]:
            print("ARTHUR_COMMENT", c["source"], json.dumps({
                "text": c["text"], "kind": c["kind"], "at": c["at"],
                "time_basis": c["time_basis"],
            }, ensure_ascii=False))
    for card in s.get("cards", []):
        if _is_local_card(card):
            _report_local_card(card)
    if s.get("cards_ok") is not True:
        print("PANEL CARDS UNVERIFIED:", s["cards_ok"])
    _pages_brief(seat)
    _board(seat)
    return p, st


def evaluate(seat, st, current_snapshot=None):
    since = st["head_epoch"] - 60
    disp = wt.ledger_dispositions(seat, since)  # PO-Heron r1367: restored; the 21:25 edit dropped it (NameError in tail)
    pre = st["pre"].get("inbox_frontier")
    now = current_snapshot if current_snapshot is not None else snapshot(seat, pre)
    open_items, unverified = [], []
    if pre is None:
        # Old heads need explicit CAS migration, not a new cutoff hiding arrivals.
        unverified.append("inbox_frontier_missing_run_head")
        pre = {"entries": [], "errors": [], "resolved_read": []}
    reconciled = st.get("head_error_reconciliations", [])
    resolved_errors = {row["error"] for row in reconciled}
    unverified.extend("inbox:" + error for error in pre["errors"] if error not in resolved_errors)
    current = now["inbox_frontier"]
    unverified.extend("inbox:" + error for error in current["errors"])
    pre_letters = {e["id"]: e for e in pre["entries"]}
    pre_letters.update((row["corrected_entry"]["id"], row["corrected_entry"]) for row in reconciled)
    now_letters = {e["id"]: e for e in current["entries"]}
    resolved = set(pre.get("resolved_read", []))
    for identity, entry in pre_letters.items():
        present = now_letters.get(identity)
        if present is None:
            continue
        d = _letter_disposition(entry, disp, allow_file=not entry.get("source_disposition_required", False))
        in_root = any("/" not in location for location in present["locations"])
        if in_root:
            if d not in ("delegated", "blocked"):
                open_items.append(("letter", entry["name"]))
        elif identity not in resolved and d not in ("done", "delegated", "blocked"):
            # A move into read is not a disposition; keep the verified head identity.
            open_items.append(("letter", present["locations"][0]))
    now_card_ids = {c["id"] for c in now["cards"]}
    now_lane = {c["id"]: c.get("lane") for c in now["cards"]}
    # School-Heron NOTICE d9c80abb40cc（Arthur 2026-11-20 08:43「I&A的不是你的嗎? 你worktime flow 沒有看notion?」）：
    # I&A／Processed／Arthur 已回 的卡輪到席位動手，不能用 blocked 帶過；PO-Heron r1327。
    action_lanes = {"Issue&&Agenda", "Processed", "Arthur 已回"}
    for c in st["pre"]["cards"]:
        # Arthur 2026-11-21 17:03「啊Hot那邊 processed跟I&A的你沒收啊」：本地卡（hot／scrumban cards）
        # 進了 action lane 一樣要 done/delegated，不能再整批跳過；PO-Heron r1358。
        if _is_local_card(c) and (now_lane.get(c["id"]) or c.get("lane")) not in action_lanes:
            continue
        d = (disp.get(c["id"]) or "").split(":")[0]
        lane = now_lane.get(c["id"]) or c.get("lane")
        if c["id"] in now_card_ids and (d not in ("done", "delegated", "blocked")
                                         or (d == "blocked" and lane in action_lanes)):
            open_items.append(("card", c["title"][:60]))
        elif c["id"] in now_card_ids and d == "done" and lane in action_lanes:
            # Arthur 2026-11-22 15:24「我看你卡也都沒收」：ledger 記 done 但卡欄沒改＝沒收；done 必須把欄移出 Processed／I&A（PO-Heron r1405，P&R-PO-Heron-65）。
            open_items.append(("card", c["title"][:44] + f"（記 done 但欄仍是 {lane}）"))
    for sid in st["manual"]:
        d = (disp.get("step:" + sid) or "").split(":")[0]
        if d not in ("done", "skip"):
            open_items.append(("step", sid))
    if st["pre"].get("cards_ok") is not True or now.get("cards_ok") is not True:
        unverified.append("wpt_cards")
        for source in (st["pre"].get("cards_ok"), now.get("cards_ok")):
            if source is not True:
                unverified.append("cards_source:" + str(source)[:120])
    new_entries = [e for e in current["entries"] if e["id"] not in pre_letters]
    new_letters = [e["locations"][0] for e in new_entries]
    for entry in new_entries:
        if (any(location.startswith("read/") for location in entry["locations"])
                and _letter_disposition(entry, disp) not in ("done", "delegated", "blocked")):
            open_items.append(("letter", entry["locations"][0]))
    pre_card_ids = {c["id"] for c in st["pre"]["cards"]}
    new_cards = [c for c in now["cards"] if c["id"] not in pre_card_ids]
    local_changes = []
    if now.get("cards_ok") is True:
        local_pre = {c["id"]: c for c in st["pre"].get("cards", []) if _is_local_card(c)}
        local_now = {c["id"]: c for c in now["cards"] if _is_local_card(c)}
        for identity, card in local_now.items():
            previous_card = local_pre.get(identity)
            if previous_card is None:
                local_changes.append({"event": "new_card", "card": card, "annotations_added": card.get("annotations") or []})
                continue
            changed = []
            if previous_card.get("lane") != card.get("lane"): changed.append("lane")
            if previous_card.get("category") != card.get("category"): changed.append("category")
            old_annotations = {a.get("id") for a in previous_card.get("annotations", []) if a.get("id")}
            added_annotations = [a for a in card.get("annotations", []) if a.get("id") not in old_annotations]
            if changed or added_annotations:
                local_changes.append({"event": "updated_card", "card": card,
                                      "from_lane": previous_card.get("lane"), "fields_changed": changed,
                                      "annotations_added": added_annotations})
        for identity, previous_card in local_pre.items():
            if identity not in local_now:
                local_changes.append({"event": "left_actionable_lanes", "card": previous_card})
    arthur_new = [e["locations"][0] for e in new_entries
                  if ARTHUR.search(e["name"]) or e.get("sender") == "Arthur"]
    # Content digests detect local answers even after clock skew or restored mtimes.
    previous_watch = st["pre"].get("watch") or {}
    for cid, w in (now.get("watch") or {}).items():
        previous = previous_watch.get(cid, {})
        if (w.get("signature") != previous.get("signature")
                and (w.get("n") or previous.get("n"))):
            arthur_new.append("comment:" + w["source"] + " " + w["title"])
    return open_items, unverified, new_letters, new_cards, arthur_new, local_changes
def review_epoch(state, now=None):
    """A local same-turn recheck refreshes observation only, never the cutoff."""
    base = state.get("head_epoch", 0)
    r = state.get("desktop_review")
    if (not isinstance(r, dict) or state.get("scope") != "desktop_local"
            or state.get("node") != _node_id() or not state.get("desktop_turn")
            or state.get("loop") != 0 or state.get("carried")
            or any(not state.get(k) or state[k] != r.get(k)
                   for k in ("seat", "desktop_turn", "head_epoch", "node", "harness"))):
        return base
    checked = r.get("at")
    if type(checked) not in (float, int) or not base < checked <= (time.time() if now is None else now):
        return base
    if not state.get("pre", {}).get("inbox_frontier") or r.get("pre_sha256") != _pre_digest(state):
        return base
    try:
        cur = json.loads((WORK / "Obsidian/BH/Harness/current.json").read_bytes())
    except (OSError, ValueError):
        return base
    return checked if isinstance(cur, dict) and cur.get("revision") == state["harness"] else base


def _pre_digest(state):
    return hashlib.sha256(json.dumps(state["pre"], sort_keys=True).encode()).hexdigest()


def review_desktop(seat, state, turn, before_replace):
    if (state.get("seat") != seat or state.get("scope") != "desktop_local"
            or not turn or state.get("desktop_turn") != turn or state.get("loop") != 0
            or state.get("carried") or state.get("node") != _node_id()
            or not state.get("pre", {}).get("inbox_frontier")):
        return False
    import panel_attempt
    def guard(raw):
        before_replace(raw)
        if (matching_release(seat, state, _load(STATE / f"{seat}.release.json"))
                or panel_attempt.read(STATE, seat, (state["head_at"], state["head_epoch"]))):
            raise ValueError("PANEL_REVIEW_CONFLICT")
    current = snapshot(seat, state["pre"]["inbox_frontier"], local_only=True)
    opened, unknown, letters, cards, arthur, changes = evaluate(seat, state, current_snapshot=current)
    if unknown or not current.get("cards_ok"):
        return False
    review = {k: state[k] for k in ("seat", "desktop_turn", "head_epoch", "node", "harness")}
    review.update(at=time.time(), pre_sha256=_pre_digest(state), pending=len(opened),
                  letters=len(letters), cards=len(cards), arthur=len(arthur), changes=len(changes))
    updated = dict(state, desktop_review=review)
    if review_epoch(updated) != review["at"]:
        return False
    _save_state(seat, updated, before_replace=guard)
    return True


def _peek_result(seat, state, current_snapshot=None):
    """Return the CLI peek decision from one read snapshot without changing panel state."""
    if time.time() - review_epoch(state) > 6 * 3600:
        return {"available": False, "state": "STALE_HEAD",
                "verdict": "PANEL PEEK STALE_HEAD", "exit_code": 1}
    opened, unverified, new_letters, new_cards, arthur_new, local_changes = evaluate(
        seat, state, current_snapshot=current_snapshot)
    new_count = len(new_letters) + len(new_cards) + sum(
        change["event"] != "new_card" for change in local_changes)
    if any(item.startswith("inbox") for item in unverified):
        verdict, exit_code = "PANEL PEEK UNVERIFIED", 3
    elif opened:
        verdict, exit_code = "PANEL PEEK BLOCKED", 1
    elif (new_count >= NEW_THRESHOLD or arthur_new or local_changes) and state["loop"] < MAX_LOOPS:
        verdict, exit_code = "PANEL PEEK WOULD_LOOP_TO_HEAD", 2
    elif unverified:
        verdict, exit_code = "PANEL PEEK UNVERIFIED", 3
    else:
        verdict, exit_code = "PANEL PEEK WOULD_RELEASE", 0
    return {
        "available": True, "state": verdict.removeprefix("PANEL PEEK "),
        "verdict": verdict, "exit_code": exit_code,
        "pre_open": len(opened), "new": new_count,
        "arthur_new": len(arthur_new), "loop": state["loop"],
        "unverified": unverified,
        "open_items": [{"kind": kind, "item": value} for kind, value in opened],
        "new_letters": new_letters, "new_cards": new_cards,
        "arthur_new_items": arthur_new, "local_changes": local_changes,
    }


def matching_release(seat, head, receipt):
    """A tail receipt applies only to its own seat and observed head iteration."""
    if not (head and receipt and head.get("seat") == receipt.get("seat") == seat
            and head.get("head_at") and head["head_at"] == receipt.get("head_at")
            and type(head.get("loop")) is int and head["loop"] == receipt.get("loops")
            and isinstance(receipt.get("release_id"), str) and receipt["release_id"]):
        return False
    if "head_epoch" in receipt and receipt["head_epoch"] != head.get("head_epoch"):
        return False
    try:
        opened = datetime.fromisoformat(head["head_at"])
        closed = datetime.fromisoformat(receipt["at"])
        return opened.tzinfo is not None and closed.tzinfo is not None and closed >= opened
    except (KeyError, ValueError, TypeError):
        return False


def read_only_surface(seat):
    """Read the actual compiled panel, persisted head and CLI peek verdict without writes."""
    global READ_ONLY
    with READ_ONLY_LOCK:
        previous_read_only = READ_ONLY
        READ_ONLY = True
        try:
            default_path = FLOW_DIR / "DEFAULT.json"
            if not default_path.is_file():
                raise FileNotFoundError(default_path)
            compiled = compile_panel(seat)
            state_path = STATE / f"{seat}.json"
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else None
            frontier = state.get("pre", {}).get("inbox_frontier") if state else None
            current = snapshot(seat, frontier)
            release_path = STATE / f"{seat}.release.json"
            release = json.loads(release_path.read_text(encoding="utf-8")) if release_path.is_file() else None
            items = [dict(item, hard=bool(item.get("check"))) for item in compiled["items"]]
            head = {"state": "NO_HEAD", "head_at": None, "loop": None, "last_release": None,
                    "items": None, "manual": None}
            peek = {"available": False, "state": "NO_HEAD", "verdict": "PANEL PEEK NO_HEAD", "exit_code": 1}
            if state is not None:
                if state.get("seat") != seat:
                    raise ValueError("PANEL_HEAD_SEAT_MISMATCH")
                peek = _peek_result(seat, state, current_snapshot=current)
                pre = state["pre"]
                head = {
                    "state": ("RELEASED" if matching_release(seat, state, release) else
                              "STALE_HEAD" if peek["state"] == "STALE_HEAD" else "OK"),
                    "head_at": state["head_at"],
                    "loop": state["loop"],
                    "last_release": release.get("release_id") if release else None,
                    "items": {
                        "letters": pre.get("letters"),
                        "cards": pre.get("cards"),
                        "manual": state.get("manual"),
                    },
                    "cards_state": "OK" if pre.get("cards_ok") is True else "UNVERIFIED",
                    "cards_error": None if pre.get("cards_ok") is True else pre.get("cards_ok"),
                    "manual": state.get("manual"),
                    "age_seconds": max(0, round(time.time() - state["head_epoch"])),
                }
            cards = current["cards"]
            own_cards = [card for card in cards if wt.is_local_card(card)]
            hot_cards = [card for card in own_cards
                         if str(card.get("id", "")).startswith("obsidian:Main/human/hot/")]
            ledger = read_pr_ledger(seat)
            liveness = None
            if seat.startswith("PO-"):
                liveness = {}
                panel_liveness(report=liveness)
            layer_paths = {
                "GLOBAL": FLOW_DIR / "DEFAULT.json",
                "CLUSTER": FLOW_DIR / f"CLUSTER-{compiled['kind']}.json",
                "LOCAL": FLOW_DIR / f"{seat}.json",
            }
            layer_provenance = {
                layer: {"source": str(path), "state": "OK" if path.is_file() else "MISSING"}
                for layer, path in layer_paths.items()
            }
            return {
                "mode": "seat", "seat": seat, "kind": compiled["kind"],
                "layers": compiled["layers"], "layer_provenance": layer_provenance,
                "refused_disable": compiled["refused_disable"],
                "items": items, "head": head, "peek": peek,
                "pr_ledger": ledger, "panel_liveness": liveness,
                "current": {
                    "cards_state": "OK" if current["cards_ok"] is True else "UNVERIFIED",
                    "cards_error": None if current["cards_ok"] is True else current["cards_ok"],
                    "cards": cards, "own_cards": own_cards, "hot_cards": hot_cards,
                    "letters": current["letters"],
                    "inbox_frontier": current["inbox_frontier"],
                    "peers": current["peers"],
                },
            }
        finally:
            READ_ONLY = previous_read_only


def peek_summary(seat):
    """Return the read-only surface used by the WB endpoint; peek remains the CLI entrypoint."""
    return read_only_surface(seat)




def release(seat, st, carried):
    body = json.dumps({"seat": seat, "head_at": st["head_at"], "loop": st["loop"], "carried": carried}, sort_keys=True)
    rid = hashlib.sha256((body + _now()).encode()).hexdigest()[:12]
    rec = {"release_id": rid, "seat": seat, "at": _now(), "head_at": st["head_at"], "head_epoch": st["head_epoch"], "loops": st["loop"],
           "harness": st.get("harness"), "carried_to_next_round": carried}
    (STATE / f"{seat}.release.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    _board(seat)
    with open(STATE / f"{seat}.release.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rid


def check_root_return(seat):
    plan = WORK / ".bh" / "Thread" / wt.kind_of(seat) / seat / "Plan"
    return root_return_gate.for_seat(plan, seat)


def tail(seat):
    sp = _state_path(seat)
    _personal_view(seat)
    if not sp.exists():
        print("PANEL BLOCKED NO_HEAD：本輪沒有 head 讀數，先跑 panel.py head"); return 1
    st = json.loads(sp.read_text(encoding="utf-8"))
    def refused(code, reason):
        import panel_attempt
        panel_attempt.record(STATE, seat, (st["head_at"], st["head_epoch"]), "panel-tail", [reason])
        return code

    if time.time() - review_epoch(st) > 6 * 3600:
        print("PANEL BLOCKED STALE_HEAD：head 讀數超過 6 小時（多半是對話壓縮後沒重跑），先跑 panel.py head"); return refused(1, "STALE_HEAD")
    open_items, unverified, new_letters, new_cards, arthur_new, local_changes = evaluate(seat, st)
    n_new = len(new_letters) + len(new_cards) + sum(change["event"] != "new_card" for change in local_changes)
    print(json.dumps({"pre_open": len(open_items), "new": n_new, "arthur_new": len(arthur_new),
                      "loop": st["loop"], "unverified": unverified}, ensure_ascii=False))
    for k, v in open_items:
        print("OPEN", k, v)
    _report_local_changes(local_changes)
    if any(item.startswith("inbox") for item in unverified):
        print("PANEL UNVERIFIED：", ",".join(unverified), "讀不到，不放行；超過 30 分鐘就開卡給 Arthur"); return refused(3, "SOURCE_UNVERIFIED")
    if open_items:
        print("PANEL BLOCKED：本輪事務尚未完成 disposition"); return refused(1, "OPEN_DISPOSITIONS")
    if (n_new >= NEW_THRESHOLD or arthur_new or local_changes) and st["loop"] < MAX_LOOPS:
        head(seat, loop=st["loop"] + 1, carried=st.get("carried"))
        for n in new_letters:
            print("NEW", n)
        nxt = st["loop"] + 1
        print(f"PANEL LOOP_TO_HEAD：worktime 中新增 {n_new} 項（Arthur {len(arthur_new)}），已重跑 head，第 {nxt} 圈"); return 2
    if unverified:
        print("PANEL UNVERIFIED：", ",".join(unverified), "讀不到，不放行；超過 30 分鐘就開卡給 Arthur"); return refused(3, "SOURCE_UNVERIFIED")
    carried = new_letters + [c["title"][:60] for c in new_cards]
    carried.extend(f'{change["event"]}: {change["card"].get("id")}' for change in local_changes)
    # 根問題帳逾期棘輪（PO-Heron r1692；Arthur 2026-12-07 09:59「還有持續追蹤 還有你的panel在說謊」：worktime tail 的
    # ROOT_STALE 早就 FAIL 40 條，但 panel tail 不看它照樣 RELEASE）。逾期條數不得比上次放行多；上次 >0 時這次要更少。
    _rs, _rp = None, None
    try:
        from root_stale import root_stale as _root_stale
        _rs = _root_stale(WORK, seat)
        _rp = _state_path(seat).with_name(f"{seat}.root-stale.json")
        _rec = json.loads(_rp.read_text(encoding="utf-8")) if _rp.exists() else {}
        # 同一輪（同一個 head）重跑 tail 不算新一次放行；棘輪只比上一輪（Arthur 12-07 12:08 放行 PO-Heron-r1692-panel-ratchet-same-round）
        _prev = _rec.get("count") if _rec.get("head_epoch") != st.get("head_epoch") else _rec.get("prev_count")
        for _r in _rs[:5]:
            print("ROOT_STALE", _r[0], _r[2], _r[1])
        print("ROOT_STALE_COUNT", len(_rs), "上次放行", _prev)
        if _prev is not None and len(_rs) > 0 and len(_rs) >= _prev:
            print(f"PANEL BLOCKED ROOT_STALE：根問題帳逾期 {len(_rs)} 條，沒有比上次放行（{_prev}）少；本輪至少關掉或重排一條（附讀回），不能只改日期"); return refused(1, "ROOT_STALE")
    except Exception as _e:
        _rs, _rp = None, None
        print("ROOT_STALE_CHECK_ERROR", type(_e).__name__, str(_e)[:120])
    root_verdict = check_root_return(seat)
    if root_verdict.status != "UNSCOPED" and root_return_gate.output(root_verdict, "checkpoint"):
        return refused(4, "ROOT_RETURN")
    rid = release(seat, st, carried)
    if _rs is not None and _rp is not None:
        _rp.write_text(json.dumps({"count": len(_rs), "prev_count": _prev, "head_epoch": st.get("head_epoch"), "release": rid, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, ensure_ascii=False), encoding="utf-8")
    print(f"PANEL RELEASE {rid}" + (f"（{len(carried)} 項新事務帶到下一輪）" if carried else ""))
    return 0


def peek(seat):
    """Read-only tail verdict; never creates state, re-heads, or writes a release."""
    global READ_ONLY
    with READ_ONLY_LOCK:
        previous_read_only = READ_ONLY
        READ_ONLY = True
        try:
            state_path = STATE / f"{seat}.json"
            if not state_path.is_file():
                print("PANEL PEEK NO_HEAD")
                return 1
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state.get("seat") != seat:
                raise ValueError("PANEL_HEAD_SEAT_MISMATCH")
            result = _peek_result(seat, state)
            if not result["available"]:
                print(result["verdict"])
                return result["exit_code"]
            print(json.dumps({
                "peek": True, "pre_open": result["pre_open"], "new": result["new"],
                "arthur_new": result["arthur_new"], "loop": result["loop"],
                "unverified": result["unverified"],
                "paused_peers": sorted(alias for alias, root in _peers().items() if peer_paused(alias, root)),
            }, ensure_ascii=False))
            _report_local_changes(result["local_changes"])
            print(result["verdict"])
            root_verdict = check_root_return(seat)
            if root_verdict.status != "UNSCOPED" and root_return_gate.output(root_verdict, "checkpoint"):
                return 4
            return result["exit_code"]
        finally:
            READ_ONLY = previous_read_only


def show(seat):
    p = compile_panel(seat)
    st = _load(_state_path(seat))
    rel = _load(STATE / f"{seat}.release.json")
    print(json.dumps({"seat": seat, "layers": p["layers"], "refused_disable": p["refused_disable"],
                      "items": [{k: x.get(k) for k in ("layer", "phase", "id", "check")} | {"hard": bool(x.get("check"))} for x in p["items"]],
                      "head_at": st.get("head_at"), "loop": st.get("loop"), "last_release": rel.get("release_id")},
                     ensure_ascii=False, indent=1))
    return 0


def cry(seat, msg):
    p = compile_panel(seat)
    st = _load(_state_path(seat))
    body = Path(STATE / f"{seat}.cry.md")
    body.write_text("\n".join([
        f"# {seat} → PO-Heron｜panel cry", "", msg, "",
        "## 當下 panel", "```json",
        json.dumps({"layers": p["layers"], "head_at": st.get("head_at"), "loop": st.get("loop"),
                    "items": [x.get("id") for x in p["items"]]}, ensure_ascii=False, indent=1),
        "```"]), encoding="utf-8")
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    rid = f"{seat}.PanelCry.{ts}"
    r = subprocess.run(["bash", str(WORK / ".bh/scripts/bh-router.sh"), "thread-notice", "--kind", "Heron",
                        "--recipient", "PO-Heron", "--sender", seat, "--request-id", rid,
                        "--topic", "panel-cry", "--notice-kind", "NOTICE", "--body-file", str(body)],
                       capture_output=True, text=True, timeout=180)
    print(r.stdout.strip()[-300:] or r.stderr.strip()[-300:])
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["head", "tail", "peek", "show", "cry", "migrate-head", "reconcile-head-error"])
    ap.add_argument("--seat", required=True)
    ap.add_argument("--msg", default="")
    ap.add_argument("--expected-head-sha256", help="exact preserved head SHA256 for migration or error reconciliation")
    ap.add_argument("--withdrawal-receipt", type=Path)
    ap.add_argument("--producer-thread", type=Path)
    ap.add_argument("--custody-receipt", type=Path)
    a = ap.parse_args()
    if a.phase == "reconcile-head-error":
        if (not a.expected_head_sha256 or not re.fullmatch(r"[0-9a-f]{64}", a.expected_head_sha256)
                or not all((a.withdrawal_receipt, a.producer_thread, a.custody_receipt))):
            ap.error("reconcile-head-error requires exact head SHA, withdrawal, producer Thread and native custody receipts")
        return reconcile_head_error(a.seat, a.expected_head_sha256, a.withdrawal_receipt,
                                    a.producer_thread, a.custody_receipt)
    if a.phase == "migrate-head":
        if not a.expected_head_sha256 or not re.fullmatch(r"[0-9a-f]{64}", a.expected_head_sha256):
            ap.error("migrate-head requires --expected-head-sha256")
        return migrate_head(a.seat, a.expected_head_sha256)
    if a.phase == "head":
        p, st = head(a.seat)
        print(json.dumps({"seat": a.seat, "pre_letters": len(st["pre"]["letters"]), "pre_cards": len(st["pre"]["cards"]),
                          "manual_steps": len(st["manual"]), "refused_disable": p["refused_disable"]}, ensure_ascii=False))
        return 0
    if a.phase == "tail":
        return tail(a.seat)
    if a.phase == "show":
        return show(a.seat)
    if a.phase == "peek":
        return peek(a.seat)
    if not a.msg:
        print("cry 要寫 --msg：哪裡用得不開心、你希望怎麼改"); return 1
    return cry(a.seat, a.msg)


if __name__ == "__main__":
    raise SystemExit(main())
