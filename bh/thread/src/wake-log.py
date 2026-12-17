#!/usr/bin/env python3
"""醒來帳（PO-Heron r1670，PR-PO-Heron-429）。Arthur 2026-12-03 20:16「你說得出H跟G各自醒了幾次 再什麼時候嗎？」。
每個席位每次醒來的第一個指令順手記一行；panel 與 summary 彙整每席每天幾次、什麼時候、誰叫醒的。
目標函數：最小化「數不到的醒來」（漏記＋漏醒）；限制：每次醒來多出的 token ≤ 300。
帳：<WORK>/Obsidian/BH/agent/wake-ledger/<YYYY-MM-DD>.<節點>.jsonl（每台只追加自己的檔，三台同步；r1699 前的 <YYYY-MM-DD>.jsonl 與衝突副本照樣讀）。
代謝（r1672）：panel 每輪跑 roll——14 天前的日帳彙整進 wake-ledger/summary/<年-月>.json（每席每天幾次、誰叫醒、時間），原檔移 wake-ledger/_cold/，只搬不刪。
觀察（r1672）：panel 每輪印 WAKE_GAP（同席兩次醒來隔超過 90 分：查是漏醒還是本來就閒，用來調自醒間隔、該叫醒 G 側就開卡）、
  WAKE_STALE（發版後才醒卻讀到舊版 Harness：當發版沒到齊處理）、新發現的 WAKE_DUP（同一事件記兩筆；彙整只算一次）。
  每席每天次數 × 每次必讀字數＝目標函數 token 一項的實測。
用法：
  wake-log.py add --seat PO-Heron --kind self|arthur|thread [--trigger trig_…] [--fired-at 2026-12-03T21:05:00+08:00] [--delivery-id …]
事件識別（r1675，PO-Goose 868d3f1c30c7、School-Goose d21ea7bf86c8）：只有正面識別相等才算同一事件——--delivery-id 相同，或 trigger 與 fired-at 兩者都有值且相同；
  缺任何一項就各記各的（同一排程、排定時間空白的兩次投遞是兩次真的醒來）。add、summary、observe 共用 unique()：同 trigger＋fired_at 先記無 id、後補 delivery_id 算同一事件（識別升級，r1676）。
冷存（r1675）：roll 搬進 _cold/ 時同名檔不覆蓋——內容相同只留一份，不同就用 <日期>.<sha8>.jsonl 另存；彙整讀同一天所有原件（含 Syncthing 衝突副本與 _cold/），整行相同的只算一次。
  wake-log.py summary [--date 2026-12-03] [--seat PO-Heron] [--json]
kind：self＝自己排的時間到了；arthur＝Arthur 在對話或 WB 叫；thread＝收到信由 WAG 叫醒。"""
import argparse, datetime, json, os, shutil, socket, sys
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
DIR = WORK / "Obsidian/BH/agent/wake-ledger"
KINDS = ("self", "arthur", "thread")


def now():
    return datetime.datetime.now().astimezone()


def harness_rev():
    try:
        return json.loads((WORK / "Obsidian/BH/Harness/current.json").read_text(encoding="utf-8"))["revision"][:12]
    except Exception:
        return ""


def event_key(r):
    """正面事件識別；None＝沒有識別，不能拿來去重（r1675）。"""
    if r.get("delivery_id"):
        return (r.get("seat"), "id", r["delivery_id"])
    if r.get("trigger") and r.get("fired_at"):
        return (r.get("seat"), r["trigger"], r["fired_at"])
    return None


def unique(rs):
    """逐筆判斷是不是同一事件的重複（r1676，PO-Goose 726867b1f09d 差額二）：回傳 [(列, 是否重複, 是否識別升級)]。
    delivery_id 相同＝同一事件；(席, trigger, fired_at) 兩者都有值且相同、其中一筆沒有 delivery_id＝識別升級，算同一事件；
    兩個不同 delivery_id 即使 trigger 與 fired_at 相同，也是兩次真的醒來。"""
    ids, tf_ids, tf_free, out = set(), {}, set(), []
    for r in sorted(rs, key=lambda r: r.get("started_at", "")):
        i = r.get("delivery_id") or ""
        tf = (r.get("seat"), r.get("trigger"), r.get("fired_at")) if r.get("trigger") and r.get("fired_at") else None
        if i:
            if (r.get("seat"), i) in ids:
                out.append((r, True, False)); continue
            ids.add((r.get("seat"), i))
            if tf is not None:
                tf_ids.setdefault(tf, set()).add(i)
                if tf in tf_free:
                    tf_free.discard(tf); out.append((r, True, True)); continue
            out.append((r, False, False))
        elif tf is not None:
            if tf in tf_free or tf in tf_ids:
                out.append((r, True, False)); continue
            tf_free.add(tf); out.append((r, False, False))
        else:
            out.append((r, False, False))
    return out


def add(seat, kind, trigger="", fired_at="", ledger_dir=None, delivery_id=""):
    t = now(); d = Path(ledger_dir or DIR); d.mkdir(parents=True, exist_ok=True)
    # r1672（PO-Goose 12-03 21:41 反審）：同一個排程事件投遞兩次只記一筆；r1675：只有正面識別相等才算同一事件
    rec = {"seat": seat, "kind": kind, "started_at": t.isoformat(timespec="seconds"), "fired_at": fired_at or "",
           "trigger": trigger or "", "delivery_id": delivery_id or "", "node": (os.environ.get("BH_NODE") or socket.gethostname()).split(".")[0].lower(),
           "harness": harness_rev(), "rid": os.urandom(4).hex()}  # rid：每次 add 一個，副本整行相同才併、兩次真醒來不會被當成副本
    up = False
    if event_key(rec):
        for r, dup, upg in unique(rows(t.strftime("%Y-%m-%d"), d) + [rec]):
            if r is rec and dup and not upg:
                return dict(rec, duplicate=True)
            up = up or (r is rec and upg)
    if not rec["delivery_id"]:
        del rec["delivery_id"]
    # r1699（Study-Heron 12-06 19:09 回報：多台同時追加同一日帳→Syncthing 衝突、29 份副本）：每台各寫 <日期>.<節點>.jsonl，讀取一律收同日全部檔
    with open(d / (t.strftime("%Y-%m-%d") + "." + rec["node"] + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # 識別升級列照寫（留住 delivery_id，之後另一個 id 才認得是另一次），回報成 duplicate、彙整只算一次
    return dict(rec, duplicate=True, upgrade=True) if up else rec


def day_files(date, d):
    """同一天的所有原件：日帳、Syncthing 衝突副本、_cold/ 裡的同日檔（r1675）。"""
    fs = [p for p in sorted(d.glob(date + "*.jsonl")) if p.is_file()]
    if (d / "_cold").is_dir():
        fs += [p for p in sorted((d / "_cold").glob(date + "*.jsonl")) if p.is_file()]
    return fs


def rows(date=None, ledger_dir=None):
    d = Path(ledger_dir or DIR); date = date or now().strftime("%Y-%m-%d")
    out, seen = [], set()
    for p in day_files(date, d):
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line in seen:
                continue
            seen.add(line)
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def summary(date=None, seat=None, ledger_dir=None):
    return _summarize(unique(rows(date, ledger_dir)), seat)


def _summarize(ordered, seat=None):
    by = OrderedDict()
    for r, dup, _ in ordered:
        if dup or (seat and r.get("seat") != seat):
            continue
        s = by.setdefault(r["seat"], {"n": 0, "self": 0, "arthur": 0, "thread": 0, "times": []})
        s["n"] += 1; s[r.get("kind", "self")] = s.get(r.get("kind", "self"), 0) + 1
        s["times"].append(r["started_at"][11:16] + {"self": "", "arthur": "A", "thread": "T"}.get(r.get("kind"), "?"))
    return by


def on_demand_only(seat):
    """r1710（Arthur 2026-12-07 01:05「Finch一樣有所有domain的Finch 你是PO-Finch 但不同的是 Goose ,Heron都是各席自醒 你是只有你自己醒並按需叫你手下的domain Finch」）：
    Finch 集群只有 PO-Finch 自醒；<Domain>-Finch 由 PO-Finch 按需叫醒，不排自醒、隔太久不算缺醒。"""
    s = (seat or "").strip()
    # 2026-12-07 19:13 Finch 改名回 Heron（bh.mem 1000008289）：<Domain>-Heron 同樣按需叫醒，只有 PO-Heron 自醒
    return (s.endswith("-Finch") and s != "PO-Finch") or (s.endswith("-Heron") and s != "PO-Heron")


def observe(date=None, ledger_dir=None, current="", released_at=None, gap_min=90):
    """觀察（r1672）：GAP＝同一席兩次醒來隔超過 gap_min 分；STALE＝發版後才醒卻讀舊版 Harness；DUP＝同一事件記了兩筆。"""
    return _observe(unique(rows(date, ledger_dir)), current, released_at, gap_min)


def _observe(ordered, current, released_at, gap_min, reported=None):
    out = []
    by = OrderedDict()
    for r, dup, _ in ordered:
        if dup:
            if reported is not None:
                digest = sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()
                if digest in reported:
                    continue
                reported.add(digest)
            out.append({"kind": "DUP", "seat": r.get("seat"), "at": r.get("started_at", "")[11:16]})
            continue
        by.setdefault(r.get("seat"), []).append(r)
    for seat, lst in by.items():
        ts = [datetime.datetime.fromisoformat(r["started_at"]) for r in lst if r.get("started_at")]
        for a, b in zip(ts, ts[1:]):
            g = (b - a).total_seconds() / 60
            if g > gap_min and not on_demand_only(seat):
                out.append({"kind": "GAP", "seat": seat, "from": a.strftime("%H:%M"), "to": b.strftime("%H:%M"), "min": int(g)})
        if current and released_at:
            for r in lst:
                h = r.get("harness", "")
                if h and not current.startswith(h) and datetime.datetime.fromisoformat(r["started_at"]) > released_at:
                    out.append({"kind": "STALE", "seat": seat, "at": r["started_at"][11:16], "read": h, "current": current[:12]})
    return out


def panel_snapshot(prior=None, *, date=None, ledger_dir=None, current="", released_at=None):
    """Read one day once and only show newly observed duplicate rows on this panel."""
    date = date or now().strftime("%Y-%m-%d")
    ordered = unique(rows(date, ledger_dir))
    prior = prior or {}
    reported = set(prior.get("reported", ())) if prior.get("date") == date else set()
    observations = _observe(ordered, current, released_at, 90, reported)
    receipt = {"date": date, "reported": sorted(reported)}
    return _summarize(ordered), observations, receipt


def _to_cold(q, cold):
    """搬進 _cold/，不覆蓋（r1675）：同名同內容只留一份，同名不同內容另存 <名>.<sha8>.jsonl。"""
    import hashlib
    dst = cold / q.name
    if not dst.exists():
        shutil.move(str(q), dst); return dst
    a, b = q.read_bytes(), dst.read_bytes()
    if a == b:
        q.unlink(); return dst
    alt = cold / (q.name[:-6] + "." + hashlib.sha256(a).hexdigest()[:8] + ".jsonl")
    if alt.exists() and alt.read_bytes() == a:
        q.unlink(); return alt
    shutil.move(str(q), alt); return alt


def roll(keep_days=14, ledger_dir=None, today=None):
    """代謝（r1672）：超過 keep_days 天的日帳彙整進 summary/<YYYY-MM>.json（每席每天幾次、誰叫醒、時間），原檔移 _cold/（只搬不刪）。"""
    d = Path(ledger_dir or DIR); today = today or now().date(); moved = []
    # r1676（PO-Goose 726867b1f09d 差額一）：主日帳已進 _cold、只剩同日衝突副本晚到時也要重算月摘要，所以按日期收所有 <日期>*.jsonl
    for stem in sorted({p.name[:10] for p in d.glob("????-??-??*.jsonl") if p.is_file()}):
        try:
            day = datetime.date.fromisoformat(stem)
        except ValueError:
            continue
        if (today - day).days <= keep_days:
            continue
        sm = d / "summary" / (stem[:7] + ".json"); sm.parent.mkdir(parents=True, exist_ok=True)
        cur = json.loads(sm.read_text(encoding="utf-8")) if sm.exists() else {}
        cur[stem] = summary(stem, ledger_dir=d)
        sm.write_text(json.dumps(cur, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        cold = d / "_cold"; cold.mkdir(exist_ok=True)
        for q in [x for x in sorted(d.glob(stem + "*.jsonl")) if x.is_file()]:
            _to_cold(q, cold)
        moved.append(stem)
    return moved


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("op", choices=["add", "summary", "observe", "roll"])
    ap.add_argument("--seat"); ap.add_argument("--kind", choices=KINDS); ap.add_argument("--trigger", default="")
    ap.add_argument("--fired-at", default=""); ap.add_argument("--date"); ap.add_argument("--json", action="store_true")
    ap.add_argument("--ledger-dir"); ap.add_argument("--delivery-id", default="")
    a = ap.parse_args(argv)
    if a.op == "add":
        if not (a.seat and a.kind):
            ap.error("add 要有 --seat 與 --kind")
        print(json.dumps(add(a.seat, a.kind, a.trigger, a.fired_at, a.ledger_dir, a.delivery_id), ensure_ascii=False)); return 0
    if a.op == "roll":
        print(json.dumps({"moved": roll(ledger_dir=a.ledger_dir)}, ensure_ascii=False)); return 0
    if a.op == "observe":
        try:
            cj = WORK / "Obsidian/BH/Harness/current.json"
            cur = json.loads(cj.read_text(encoding="utf-8"))["revision"]; rel = datetime.datetime.fromtimestamp(cj.stat().st_mtime).astimezone()
        except Exception:
            cur, rel = "", None
        print(json.dumps(observe(a.date, a.ledger_dir, cur, rel), ensure_ascii=False)); return 0
    s = summary(a.date, a.seat, a.ledger_dir)
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=1)); return 0
    for k, v in s.items():
        print(k, v["n"], "次（自醒 %d、Arthur %d、收信 %d）：" % (v["self"], v["arthur"], v["thread"]) + " ".join(v["times"]) + ("（按需叫醒席，不算缺醒、不計自醒率）" if on_demand_only(k) else ""))
    print("醒來帳", a.date or now().strftime("%Y-%m-%d"), "共", sum(v["n"] for v in s.values()), "次")
    return 0


if __name__ == "__main__":
    sys.exit(main())
