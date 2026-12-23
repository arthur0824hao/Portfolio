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


def unknown(reason):
    return {"value": None, "ok": None, "why": reason, "seconds": 0, "raw": "", "state": "NOT_MEASURED"}


def local_purge_status(me, ttl):
    folder = Path.home() / ".local/state/bh/purge-manifest"
    path = (folder / "node-c" if me == "node-c" else folder) / "status.json"
    try:
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 512000:
            return unknown("PURGE_STATUS_UNAVAILABLE")
        data = json.loads(path.read_bytes())
        age = time.time() - data["checked_epoch"]
        if (data.get("schema") != "bh/purge-manifest-sensor/v1" or data.get("host") != me
                or not -30 <= age <= min(ttl * 60, 300)):
            return unknown("PURGE_STATUS_STALE_OR_WRONG_NODE")
        problems = data["mismatches"]
        if not isinstance(problems, list) or not all(isinstance(m, dict) and m.get("path") for m in problems):
            return unknown("PURGE_STATUS_BAD_RESULT")
        if not problems:
            expected = {(node, ".bh/Workbench/website/" + rel) for node in ("node-a", "node-c")
                        for rel in ("backend/bh_purge_to_delete.py", "backend/routes/purge.py", "static/purge-widget.js")}
            rows = data["files"]
            if (data["unreachable"] or len(rows) != len(expected)
                    or {(row["node"], row["path"]) for row in rows} != expected
                    or any(row["ok"] is not True or not row["expect"] or row["got"] != row["expect"] for row in rows)):
                return unknown("PURGE_STATUS_INCOMPLETE")
        return {"value": len(problems), "ok": not problems, "why": "mismatch" if problems else "",
                "seconds": 0, "raw": str(data["checked_at"]), "source": str(path)}
    except (KeyError, OSError, TypeError, ValueError):
        return unknown("PURGE_STATUS_UNREADABLE")


EP_CMD = '~/.local/share/ep-cli/venv/bin/python -IB ~/Work/.bh/scripts/po/checkbook_ep.py'


def ep_bound(proof, value):
    try:
        cluster = json.loads((WORK / ".bh/Thread/.cluster/PRIMARY.json").read_bytes())
        if (type(proof["term"]) is not int or proof["term"] <= 0 or not proof["primary"]
                or (proof["primary"],proof["term"]) != (cluster["primary"],cluster["term"])):
            return False
        if value == 0:
            return (proof.get("reason") == "recovery_inactive" or
                    proof.get("evidence") in ("missing_heartbeat","stale_heartbeat","no serving worker"))
        if value != 1 or not str(proof["listener"]).isdigit() or int(proof["listener"]) <= 0:
            return False
        from uuid import UUID
        names, phase = proof["names"], proof["green_phase"]
        if not isinstance(names,list) or not isinstance(proof["evidence"],dict):
            return False
        if (phase not in (None,"standby","serving") or ("node-x-2" in names) != (phase is not None)
                or not set(names) <= {"node-x","node-x-1","node-x-2","node-x-r2"}
                or len(set(names)) != len(names) or {"node-x","node-x-1"}<=set(names)
                or {"node-x-r2","node-x-2"}<=set(names)):
            return False
        ids = [UUID(run).int for ticket,run in proof["evidence"].items()
               if isinstance(ticket,str) and ticket.isascii() and ticket.isdecimal() and int(ticket)>0 and isinstance(run,str)]
        if 0 in ids or len(set(ids)) != len(proof["evidence"]):
            return False
        serving = set(names) - {"node-x-2"}
        if phase == "serving":
            if not ((proof.get("writer")=="blue" and serving=={"node-x"})
                    or (proof.get("writer")=="green" and not serving)):
                return False
            serving = {"node-x"}
        return bool(serving) and all(type(proof["ages"][n]) in (float,int)
                                    and 0 <= proof["ages"][n] <= 90 for n in serving)
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return False


def goose_result(c, at):
    """The primary consumes the named observer's evidence, without polling that host."""
    key = c["id"]
    if key == "ep-forward-node-x" and (c.get("observe") != EP_CMD or c.get("only") != "node-a"
            or c.get("expect") != {"min":1,"unit":"條"} or type(c["expect"].get("min")) is not int):
        return unknown("EP_RULE_CHANGED")
    if key not in ("node-a-wireguard-autostart", "ep-forward-node-x") or c["expect"].get("min") != 1:
        return unknown("REMOTE_RULE_UNSUPPORTED")
    ttl = min(30, c["ttl_minutes"])
    for day in (at.date(), at.date() - datetime.timedelta(days=1)):
        src = BOOK / "log" / (day.isoformat() + "-node-a.jsonl")
        try:
            if src.is_symlink() or src.resolve() != src:
                return unknown("REMOTE_LOG_LINKED")
            with src.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - 65536))
                line = stream.read(65536).splitlines()[-1]
            entry = json.loads(line)
            r = entry["results"][key]
            observed = datetime.datetime.fromisoformat(entry["at"])
            if (r.get("host") != "node-a" or r.get("at") != entry["at"]
                    or observed.tzinfo is None or observed.astimezone(TZ).date() != day
                    or not 0 <= (at - observed).total_seconds() <= ttl * 60):
                return unknown("REMOTE_WRONG_OR_STALE")
            value = r.get("value")
            if (type(value) not in (int, float) or value not in (0, 1)
                    or r.get("ok") is not (value == 1) or r.get("expect") != "≥1條"):
                return unknown("REMOTE_INVALID")
            if key=="ep-forward-node-x" and not ep_bound(r.get("ep"), value):
                return unknown("REMOTE_EP_UNVERIFIED")
            return dict(value=value, ok=r["ok"], why="" if r["ok"] else (r.get("why","EP deviation") if key=="ep-forward-node-x" else "Goose reported service down"),
                        seconds=0, raw=str(value), source_host="node-a", source_at=entry["at"],
                        source=src.name)
        except FileNotFoundError:
            continue
        except (KeyError, IndexError, TypeError, AttributeError, OSError, ValueError):
            return unknown("REMOTE_LOG_UNREADABLE")
    return unknown("REMOTE_LOG_MISSING")


PANEL_AGE_CMD = 't=$(systemctl --user show bh-node-panel-refresh.service -p ExecMainExitTimestamp --value); echo $(( $(date +%s) - $(date -d "$t" +%s) ))'


def panel_refresh_age(c):
    """Age of the last finished refresh. Never parse a locale-specific date or count an in-flight start."""
    if (c.get("observe") != PANEL_AGE_CMD or c.get("only") != "primary"
            or c.get("expect") != {"max": 900, "unit": "s"}):
        return unknown("PANEL_RULE_CHANGED")
    fields = ("LoadState", "ActiveState", "Result", "ExecMainStatus",
              "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic")
    command = ["systemctl", "--user", "show", "bh-node-panel-refresh.service",
               "--property=" + ",".join(fields)]
    began = time.monotonic()
    for attempt in range(2):
        try:
            reply = subprocess.run(command, capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            return unknown("PANEL_UNIT_UNAVAILABLE")
        if reply.returncode or reply.stderr.strip():
            return unknown("PANEL_UNIT_READBACK")
        lines = reply.stdout.splitlines()
        values = dict(line.split("=", 1) for line in lines if "=" in line)
        if len(lines) != len(fields) or set(values) != set(fields) or values["LoadState"] != "loaded":
            return unknown("PANEL_UNIT_FIELDS")
        state = values["ActiveState"]
        if state in ("activating", "active", "deactivating", "reloading"):
            if not attempt:
                time.sleep(0.35)
                continue
            return unknown("PANEL_REFRESH_IN_PROGRESS")
        if state not in ("inactive", "failed"):
            return unknown("PANEL_UNIT_STATE")
        if state == "failed" or (values["Result"] and values["Result"] != "success"):
            return dict(value=None, ok=False, why="PANEL_REFRESH_FAILED",
                        seconds=round(time.monotonic()-began, 2), raw=values["Result"][:60])
        if values["Result"] != "success" or values["ExecMainStatus"] != "0":
            return unknown("PANEL_EXIT_UNVERIFIED")
        try:
            start = int(values["ExecMainStartTimestampMonotonic"])
            end = int(values["ExecMainExitTimestampMonotonic"])
        except ValueError:
            return unknown("PANEL_INVALID_CLOCK")
        current = time.monotonic_ns() // 1000
        if not 0 < start <= end <= current:
            return unknown("PANEL_INVALID_CLOCK")
        age = (current-end) // 1000000
        ok = age <= c["expect"]["max"]
        return dict(value=age, ok=ok, why="" if ok else "> 900",
                    seconds=round(time.monotonic()-began, 2), raw=str(age))


def selected_observation(c, me, primary, include_emergency):
    # Validate the original Goose rule before a changed owner can fall through to a local command.
    if c.get("id") == "ep-forward-node-x" and me == primary:
        return goose_result(c, datetime.datetime.now(TZ))
    owner = c.get("only")
    if owner and owner not in (me, "primary"):
        return goose_result(c, datetime.datetime.now(TZ)) if me == primary and owner == "node-a" else unknown("OTHER_HOST")
    cmd = c["observe"]
    key = c["id"]
    if key == "panel-refresh-age":
        return panel_refresh_age(c)
    if ("node-b" in cmd.lower() or "/share/nas" in cmd.lower()
            or key == "harness-aligned" and primary not in {"node-c", "node-a"}):
        if not include_emergency or (Path.home() / ".local/state/bh/node-b-contact.PAUSED").exists():
            return unknown("EMERGENCY_ONLY")
    if key == "purge-deploy-manifest" and cmd.endswith("/purge-manifest-sensor.py count"):
        return local_purge_status(me, c["ttl_minutes"])
    if key == "wb-page-liveness" and cmd.endswith("/wb-page-liveness-count.py"):
        import shlex
        cmd = "python3 -B " + shlex.quote(str(Path(__file__).with_name("wb-page-liveness-count.py")))
    if key == "weaver-bridge-parity" and include_emergency:
        cmd += " --include-emergency"
    if me == "node-a" and key == "node-shell-open@node-c":
        if cmd != "ssh -o BatchMode=yes -o ControlPath=none -o ConnectTimeout=8 node-c true":
            return unknown("PRIMARY_ROUTE_UNKNOWN")
        cmd = "ssh -o BatchMode=yes -o ControlMaster=no -o ProxyCommand=false -o ConnectionAttempts=1 -o ConnectTimeout=8 node-c true"
    if me == "node-c" and key == "node-shell-open@node-a" and not include_emergency:
        # Minun's normal ssh node-a alias silently falls back to node-b.
        if not cmd.startswith("ssh "):
            return unknown("PRIMARY_ROUTE_UNKNOWN")
        cmd = "ssh -o ControlPath=none -o 'ProxyCommand=/usr/bin/nc -w 30 <IP> 19627' " + cmd[4:]
    return observe(dict(c, observe=cmd))


def observe(c):
    t0 = time.time()
    try:
        r = subprocess.run(["bash", "-c", c["observe"]], capture_output=True, text=True, timeout=c.get("timeout", 30))
        out, rc = r.stdout.strip(), r.returncode
    except subprocess.TimeoutExpired:
        out, rc = "", "timeout"
    sec = round(time.time() - t0, 2)
    val = sec if c.get("measure") == "seconds" else out.split()[0] if out else None
    if (rc == 3 and out.startswith("UNKNOWN") and
            c["id"] in {"weaver-bridge-parity", "cf-connector-parity", "wb-page-liveness",
                         "ep-db", "wag-wake-age", "units-restart-loop"}):
        return unknown(out[:200])
    if rc in {255, "timeout"} and c["id"] in {"node-shell-open@node-a","node-shell-open@node-c"} and "ProxyCommand=" in c["observe"]:
        return unknown("PRIMARY_CHANNEL_UNAVAILABLE")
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
    import runpy
    single = runpy.run_path(str(Path(__file__).with_name("case_reconcile.py")))
    with single["writer"](CASES):
        return _sync_locked(results, at, single["save"])


def _sync_locked(results,at,save):
    before=CASES.read_bytes()
    data=yaml.safe_load(before) or {}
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
        if r["ok"] is False and open_case is None:
            nid = "C-%s-%s" % (cid, at[:16].replace(":", "").replace("-", "").replace("T", ""))
            n = {"id": nid, "label": "檢查書偏離：%s＝%s（預期 %s）" % (cid, r["value"], r["expect"]),
                 "layer": "L0", "state": "open", "check": cid, "observed": at, "verified": True,
                 "evidence": "Obsidian.BH:books/檢查書/log/" + log_name(at), "because": []}
            if n["id"] not in byid:
                nodes.append(n); opened.append(nid)
        elif r["ok"] and open_case is not None:
            open_case["state"] = "healed"; open_case["healed"] = at; healed.append(open_case["id"])
    if opened or healed:
        save(CASES, header(CASES) + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=200), before)
    return opened, healed


def run(landing=False, include_emergency=False):
    me = os.uname().nodename.split(".")[0].lower()
    # The primary shares its home. Only the two active timer hosts own this evidence.
    if me not in {"node-a", "node-c"} and not landing and not include_emergency:
        print("CHECKBOOK NOT_MEASURED OUT_OF_SCOPE")
        return 0
    book = load(BOOK / "checks.yaml")
    at = now()
    results, alerts = {}, []
    expanded = []
    try:
        pj = json.loads((WORK / ".bh/Thread/.cluster/PRIMARY.json").read_text(encoding="utf-8"))
    except Exception:
        pj = {"members": {}, "primary": None}
    if not isinstance(pj, dict):
        pj = {}
    prim = pj["primary"].strip().lower() if isinstance(pj.get("primary"), str) else ""
    members = pj.get("members")
    if not isinstance(members, dict) or not all(isinstance(m, dict) for m in members.values()):
        members = {}
    if prim not in members:
        prim = ""
    missing_roster = set()
    try:
        prev = json.loads((STATE / "status.json").read_text(encoding="utf-8")).get("results", {})
        prev = {key: row for key, row in prev.items() if row.get("host") == me}
    except Exception:
        prev = {}
    for c in book.get("checks", []):
        if me == prim and c.get("id") == "ep-forward-node-x":
            # Validate this single remote rule before placeholder or per-member expansion.
            expanded.append(c)
            continue
        if not prim and (c.get("only") == "primary" or "{primary}" in c["observe"] or c.get("per_member")):
            missing_roster.add(c["id"])
            expanded.append(dict({"expect": {}, "ttl_minutes": None}, **c))
            continue
        if c.get("only") == "primary" and me != prim:
            continue
        if "{primary}" in c["observe"]:
            if me == prim:
                continue
            c = dict(c, observe=c["observe"].replace("{primary}", prim))
        if c.get("per_member"):
            for h, m in members.items():
                if h != me and m.get("work_root") and not m.get("parent"):
                    expanded.append(dict(c, id="%s@%s" % (c["id"], h), observe=c["observe"].replace("{host}", h)))
        else:
            expanded.append(c)
    for c in expanded:
        r = (unknown("PRIMARY_ROSTER_UNAVAILABLE") if c["id"] in missing_roster
             else selected_observation(c, me, prim, include_emergency))
        e = {} if r.get("why") == "EP_RULE_CHANGED" and c["id"] == "ep-forward-node-x" else c["expect"]
        exp = ("≥%s" % e["min"] if "min" in e else "") + ("≤%s" % e["max"] if "max" in e else "") + e.get("unit", "")
        last_ok = r.get("source_at", at) if r["ok"] else prev.get(c["id"], {}).get("last_ok")
        r.update({"at": at, "expect": exp, "ttl_minutes": c["ttl_minutes"], "claim": c.get("claim"), "last_ok": last_ok, "host": me})
        results[c["id"]] = r
        if r["ok"] is False:
            alerts.append({"source": c["id"], "state": "DEVIATION %s %s" % (r["value"], r["why"]), "pr": None, "head": None})
    # 病例書只由主節點寫（每台都量、各寫自己的 status.json），避免兩台同時改 cases.yaml
    opened, healed = sync_cases(results, at) if me == prim else ([], [])
    STATE.mkdir(parents=True, exist_ok=True)
    missing = [key for key, row in results.items() if row["ok"] is None]
    st = {"unmeasured": missing, "schema": "bh/checkbook/v1", "observed_at": at, "results": results, "alerts": alerts,
          "cases_opened": opened, "cases_healed": healed}
    (STATE / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    (BOOK / "log").mkdir(exist_ok=True)
    with open(BOOK / "log" / log_name(at), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": at, "results": results, "opened": opened, "healed": healed}, ensure_ascii=False) + "\n")
    for cid, r in results.items():
        print("CHECK", cid, "NOT_MEASURED" if r["ok"] is None else "OK" if r["ok"] else "DEVIATION", r["value"], r["expect"], r["why"])
    if landing:
        bad = [k for k, r in results.items() if r["ok"] is False]
        print("LANDING", at, "FAIL " + ",".join(bad) if bad else "PARTIAL" if missing else "PASS", "unmeasured=" + ",".join(missing), "opened=%s healed=%s" % (opened, healed))
    return 3 if landing and missing_roster else 0


def metabolize(days=30):
    book = load(BOOK / "checks.yaml")
    # Only complete local calendar days qualify. Missing evidence cannot retire a check.
    if days < 1:
        raise ValueError("days must be positive")
    today = datetime.datetime.now(TZ).date()
    first = today - datetime.timedelta(days=days)
    passed, failed = {}, set()
    for f in sorted((BOOK / "log").glob("*.jsonl")):
        if f.is_symlink():
            raise ValueError("unexpected log link")
        with f.open(encoding="utf-8") as stream:
            for ln in stream:
                d = json.loads(ln)
                at = datetime.datetime.fromisoformat(d["at"])
                if at.tzinfo is None:
                    raise ValueError("timestamp has no timezone")
                day = at.astimezone(TZ).date()
                if day < first:
                    continue
                for cid, r in d["results"].items():
                    if r["ok"] is not True:
                        failed.add(cid)
                    elif day < today:
                        passed.setdefault(cid, set()).add(day)
    open_checks = {n.get("check") for n in load(CASES).get("nodes", []) if n.get("state") == "open"}
    keep, move = [], []
    for c in book.get("checks", []):
        added = datetime.datetime.fromisoformat(str(c["added"]))
        if added.tzinfo is None:
            added = added.replace(tzinfo=TZ)
        cid = c["id"]
        # A single node's successful samples cannot certify all members. Keep
        # per-member checks until an authoritative historical membership set exists.
        eligible = (not c.get("per_member") and added.astimezone(TZ).date() <= first
                    and len(passed.get(cid, ())) == days and cid not in failed
                    and cid not in open_checks)
        (move if eligible else keep).append(c)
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
    sys.exit({"run": lambda: run(include_emergency="--include-emergency" in sys.argv[2:]), "landing": lambda: run(True, "--include-emergency" in sys.argv[2:]), "metabolize": metabolize}[cmd]())
