#!/usr/bin/env python3
"""檢查書 runner（PO-Heron r1687；Arthur 12-06 04:28「第一題就加個檢查書吧 登陸測試 並且也要進行代謝」）。
正本：Obsidian/BH/books/檢查書/checks.yaml（每個事實：預期值、觀測方法、TTL）。
  run        量全部檢查，結果帶時間戳寫 ~/.local/state/bh/checkbook/status.json（panel 報警來源 checkbook）
             與 Obsidian/BH/books/檢查書/log/<日期>.jsonl；偏離預期自動在病例書開病例，恢復就標 healed（不刪）。
  landing    登陸測試＝run，加印一行 LANDING 總結；醒來（panel head 讀狀態）與部署落地後跑。
  metabolize 連續 30 天沒偏離、也沒有開著病例的檢查，從 checks.yaml 移到 retired.yaml（不並存）。
"""
import datetime, json, os, subprocess, sys, time
from pathlib import Path
import yaml

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
BOOK = WORK / "Obsidian/BH/books/檢查書"
CASES = WORK / "Obsidian/BH/books/病例書/cases.yaml"
STATE = Path.home() / ".local/state/bh/checkbook"
TZ = datetime.timezone(datetime.timedelta(hours=8))


def now():
    return datetime.datetime.now(TZ).isoformat(timespec="seconds")


def load(p):
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def dump(p, d, head=""):
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(head + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    tmp.replace(p)


def header(p):
    lines = []
    with p.open(encoding="utf-8") as stream:
        for ln in stream:
            if not ln.startswith("#"):
                break
            lines.append(ln)
    return "".join(lines)


def observe(c):
    t0 = time.time()
    try:
        r = subprocess.run(["bash", "-c", c["observe"]], capture_output=True, text=True, timeout=c.get("timeout", 30))
        out, rc = r.stdout.strip(), r.returncode
    except subprocess.TimeoutExpired:
        out, rc = "", "timeout"
    sec = round(time.time() - t0, 2)
    val = sec if c.get("measure") == "seconds" else out.split()[0] if out else None
    if rc != 0:
        return {"value": val, "ok": False, "why": "rc=%s" % rc, "seconds": sec, "raw": out[:200]}
    try:
        v = float(val)
    except (TypeError, ValueError):
        return {"value": val, "ok": False, "why": "unparsable", "seconds": sec, "raw": out[:200]}
    e = c["expect"]
    lo, hi = e.get("min"), e.get("max")
    ok = (lo is None or v >= float(lo)) and (hi is None or v <= float(hi))
    why = "" if ok else ("< %s" % lo if lo is not None and v < float(lo) else "> %s" % hi)
    return {"value": v, "ok": ok, "why": why, "seconds": sec, "raw": out[:200]}


def log_name(at):
    return "%s-%s.jsonl" % (at[:10], os.uname().nodename.split(".")[0].lower())


def sync_cases(results, at):
    data = load(CASES)
    nodes = data.setdefault("nodes", [])
    byid, open_by_check = {}, {}
    for node in nodes:
        byid[node["id"]] = node
        if node.get("state") == "open":
            try:
                # Keep the first open match, even if a legacy file has duplicates.
                open_by_check.setdefault(node.get("check"), node)
            except TypeError:
                # A non-hashable historical field cannot identify a check in results.
                continue
    opened, healed = [], []
    for cid, r in results.items():
        open_case = open_by_check.get(cid)
        if not r["ok"] and open_case is None:
            nid = "C-%s-%s" % (cid, at[:16].replace(":", "").replace("-", "").replace("T", ""))
            n = {"id": nid, "label": "檢查書偏離：%s＝%s（預期 %s）" % (cid, r["value"], r["expect"]),
                 "layer": "L0", "state": "open", "check": cid, "observed": at, "verified": True,
                 "evidence": "Obsidian.BH:books/檢查書/log/" + log_name(at), "because": []}
            if n["id"] not in byid:
                nodes.append(n); opened.append(nid)
        elif r["ok"] and open_case is not None:
            open_case["state"] = "healed"; open_case["healed"] = at; healed.append(open_case["id"])
    if opened or healed:
        dump(CASES, data, header(CASES))
    return opened, healed


def run(landing=False):
    book = load(BOOK / "checks.yaml")
    at = now()
    results, alerts = {}, []
    expanded = []
    try:
        pj = json.loads((WORK / ".bh/Thread/.cluster/PRIMARY.json").read_text(encoding="utf-8"))
    except Exception:
        pj = {"members": {}, "primary": None}
    me = os.uname().nodename.split(".")[0].lower()
    prim = (pj.get("primary") or "").lower()
    try:
        prev = json.loads((STATE / "status.json").read_text(encoding="utf-8")).get("results", {})
    except Exception:
        prev = {}
    for c in book.get("checks", []):
        if c.get("only") == "primary" and me != prim:
            continue
        if "{primary}" in c["observe"]:
            if me == prim:
                continue
            c = dict(c, observe=c["observe"].replace("{primary}", prim))
        if c.get("per_member"):
            for h, m in pj.get("members", {}).items():
                if h != me and m.get("work_root") and not m.get("parent"):
                    expanded.append(dict(c, id="%s@%s" % (c["id"], h), observe=c["observe"].replace("{host}", h)))
        else:
            expanded.append(c)
    for c in expanded:
        r = observe(c)
        e = c["expect"]
        exp = ("≥%s" % e["min"] if "min" in e else "") + ("≤%s" % e["max"] if "max" in e else "") + e.get("unit", "")
        last_ok = at if r["ok"] else prev.get(c["id"], {}).get("last_ok")
        r.update({"at": at, "expect": exp, "ttl_minutes": c["ttl_minutes"], "claim": c.get("claim"), "last_ok": last_ok, "host": me})
        results[c["id"]] = r
        if not r["ok"]:
            alerts.append({"source": c["id"], "state": "DEVIATION %s %s" % (r["value"], r["why"]), "pr": None, "head": None})
    # 病例書只由主節點寫（每台都量、各寫自己的 status.json），避免兩台同時改 cases.yaml
    opened, healed = sync_cases(results, at) if me == prim else ([], [])
    STATE.mkdir(parents=True, exist_ok=True)
    st = {"schema": "bh/checkbook/v1", "observed_at": at, "results": results, "alerts": alerts,
          "cases_opened": opened, "cases_healed": healed}
    (STATE / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    (BOOK / "log").mkdir(exist_ok=True)
    with open(BOOK / "log" / log_name(at), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": at, "results": results, "opened": opened, "healed": healed}, ensure_ascii=False) + "\n")
    for cid, r in results.items():
        print("CHECK", cid, "OK" if r["ok"] else "DEVIATION", r["value"], r["expect"], r["why"])
    if landing:
        bad = [k for k, r in results.items() if not r["ok"]]
        print("LANDING", at, "PASS" if not bad else "FAIL " + ",".join(bad), "opened=%s healed=%s" % (opened, healed))
    return 0


def metabolize(days=30):
    book = load(BOOK / "checks.yaml")
    cutoff = datetime.datetime.now(TZ) - datetime.timedelta(days=days)
    devs = {}
    for f in sorted((BOOK / "log").glob("*.jsonl")):
        for ln in f.read_text(encoding="utf-8").splitlines():
            d = json.loads(ln)
            for cid, r in d["results"].items():
                if not r["ok"]:
                    devs[cid] = d["at"]
    open_checks = {n.get("check") for n in load(CASES).get("nodes", []) if n.get("state") == "open"}
    keep, move = [], []
    for c in book.get("checks", []):
        added = datetime.datetime.fromisoformat(str(c["added"]))
        last = datetime.datetime.fromisoformat(devs[c["id"]]) if c["id"] in devs else added
        (move if last < cutoff and c["id"] not in open_checks else keep).append(c)
    if move:
        rp = BOOK / "retired.yaml"
        ret = load(rp) if rp.exists() else {"retired": []}
        for c in move:
            c["retired"] = now(); ret["retired"].append(c)
        dump(rp, ret)
        book["checks"] = keep
        dump(BOOK / "checks.yaml", book, header(BOOK / "checks.yaml"))
    print("METABOLIZE moved", [c["id"] for c in move], "kept", len(keep))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    sys.exit({"run": lambda: run(), "landing": lambda: run(True), "metabolize": metabolize}[cmd]())
