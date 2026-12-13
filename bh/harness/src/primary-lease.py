#!/usr/bin/env python3
"""主節點租約（PO-Heron r1690；Arthur 12-06 05:06「那他開不了就不應該是主節點啊 BH節點網要自動處理啊」）。
每個節點每 5 分跑一次（systemd timer bh-primary-lease）：
  1. 拉：從所有連得到的成員讀 PRIMARY.json，term 最高的覆蓋本機（舊主節點回來也會收到新 term，不會兩個主）。
  2. 量：用檢查書的 node-shell-open 觀測方法（{host} 代入）量主節點；結果寫 state 與 status.json（panel 報警來源 primary-lease）。
  3. 轉：主節點連 3 次偏離，且 succession 裡排在本機前面的候選也都連不到，本機才自立（term+1），避免兩台同時搶。
     被換下的主節點標 degraded；它要連 3 次正常才回到候選（不自動搶回，避免來回跳）。
測試：--primary-file/--state-dir 指到暫存、--simulate-down HOST 讓那台的探針一律失敗、--me 假裝是別台。
"""
import argparse, datetime, json, os, shlex, socket, subprocess, sys, time
from pathlib import Path
import yaml

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
TZ = datetime.timezone(datetime.timedelta(hours=8))
NEED = 3


def now():
    return datetime.datetime.now(TZ).isoformat(timespec="seconds")


def probe_cmd(host):
    book = yaml.safe_load((WORK / "Obsidian/BH/books/檢查書/checks.yaml").read_text(encoding="utf-8"))
    c = next(c for c in book["checks"] if c["id"] == "node-shell-open")
    return c["observe"].replace("{host}", shlex.quote(host)), float(c["expect"]["max"]), c.get("timeout", 25)


def direct_options(me, host, paused=False):
    # node-c 的一般 node-a 別名連不上時會改走經 node-b 的路；這一對固定走 node-a 開回來的反向通道，
    # 暫停旗標在不在都一樣（同 checkbook.py 與 purge-manifest-sensor.py）。paused 只留給既有呼叫，不影響路由。
    if not (me == "node-c" and host == "node-a"):
        return []
    return ["-o", "ControlMaster=no", "-o", "ControlPath=none",
            "-o", "ProxyCommand=/usr/bin/nc -w 30 <IP> 19627"]


def probe(host, me, sim, paused=False):
    if host == me:
        return True, 0.0
    if host in sim:
        return False, None
    opts = direct_options(me, host, paused)
    try:
        cmd, mx, to = probe_cmd(host)
    except (OSError, ValueError, KeyError, TypeError, StopIteration, yaml.YAMLError):
        if opts:
            return None, None
        raise
    argv = ["bash", "-c", cmd]
    if opts:
        # Run only the known checkbook shape. Never retry via the ordinary alias.
        expected = ["ssh", "-o", "BatchMode=yes", "-o", "ControlPath=none",
                    "-o", "ConnectTimeout=8", "node-a", "true"]
        try:
            if shlex.split(cmd) != expected:
                return None, None
        except ValueError:
            return None, None
        argv = ["ssh", *opts, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "node-a", "true"]
    t0 = time.monotonic()
    try:
        rc = subprocess.run(argv, capture_output=True, timeout=to).returncode
    except subprocess.TimeoutExpired:
        rc = 255
    except OSError:
        if not opts:
            raise
        return None, None
    dt = round(time.monotonic() - t0, 2)
    if opts and (rc == 255 or rc < 0):
        return None, dt
    return rc == 0 and dt <= mx, dt


def pull(members, me, sim, paused=False, events=None):
    best = None
    for name, m in members.items():
        if name == me or name in sim or not m.get("work_root") or m.get("parent"):
            continue
        try:
            r = subprocess.run(["ssh", *direct_options(me, name, paused), "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", m["host"] if m["host"] == name else name,
                                "cat %s/.bh/Thread/.cluster/PRIMARY.json" % shlex.quote(m["work_root"])],
                               capture_output=True, text=True, timeout=15)
            d = json.loads(r.stdout) if r.returncode == 0 else None
        except Exception:
            d = None
        if not d and events is not None and direct_options(me, name, paused):
            events.append("UNKNOWN direct lease pull " + name)
        if d and (best is None or d.get("term", 0) > best.get("term", 0)):
            best = d
    return best


def paused_contacts(roster, me):
    state = Path.home() / ".local/state/bh"
    for marker in (state / "node-b-contact.PAUSED", state / "node-holds/node-b"):
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            pass  # An unreadable maintenance flag cannot authorize contact.
        break
    else:
        return set()
    held = {"node-b"}
    for name, member in roster["members"].items():
        if (str(member.get("work_root", "")).startswith("/share/nas")
                or member.get("parent") == "node-b"
                or str(member.get("host", "")).split(".")[0] == "node-b"):
            held.add(name)
    return held


def record_pause(sd, me, d, reason):
    # Break both streaks. A contact pause is not a failed measurement.
    (sd / "state.json").write_text(json.dumps({"miss": 0, "ok": {}}))
    out = dict(schema="bh/primary-lease/v1", observed_at=now(), me=me,
               primary=d["primary"], term=d["term"], decision="CONTACT_PAUSED",
               probe_ok=None, miss=0, alerts=[], events=[reason])
    (sd / "status.json").write_text(json.dumps(out))
    print(json.dumps(out))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--primary-file", default=str(WORK / ".bh/Thread/.cluster/PRIMARY.json"))
    ap.add_argument("--state-dir", default=str(Path.home() / ".local/state/bh/primary-lease"))
    ap.add_argument("--me", default=socket.gethostname().split(".")[0].lower())
    ap.add_argument("--simulate-down", action="append", default=[])
    ap.add_argument("--no-pull", action="store_true")
    a = ap.parse_args()
    pf, sd, me, sim = Path(a.primary_file), Path(a.state_dir), a.me, set(a.simulate_down)
    # HOME may be shared by a fleet. Only registered node heads may update lease state.
    roster = json.loads(pf.read_text(encoding="utf-8"))
    if me not in roster.get("succession", []) or me not in roster.get("members", {}):
        print(json.dumps(dict(me=me, decision="NOT_A_NODE_HEAD")))
        return 0
    sd.mkdir(parents=True, exist_ok=True)
    st = json.loads((sd / "state.json").read_text()) if (sd / "state.json").exists() else {"miss": 0, "ok": {}}
    d = json.loads(pf.read_text(encoding="utf-8"))
    # BH local maintenance holds do not depend on Thread replication.
    holds = Path.home() / ".local/state/bh/node-holds"
    blocked = {n for n in d["members"] if (holds / n).is_file()}
    if me in blocked:
        out = dict(schema="bh/primary-lease/v1", observed_at=now(), me=me,
                   primary=d["primary"], term=d["term"], decision="MAINTENANCE",
                   probe_ok=False, miss=0, alerts=[], events=["local hold"])
        (sd / "status.json").write_text(json.dumps(out))
        print(json.dumps(out))
        return 0
    held = paused_contacts(d, me)
    if me in held or d["primary"] in held:
        return record_pause(sd, me, d, "local contact pause")
    sim.update(blocked - held)  # Never count a paused NAS node as a measured failure.
    events = []
    if not a.no_pull:
        far = pull(d.get("members", {}), me, sim | held, paused="node-b" in held, events=events)
        if far and far.get("term", 0) > d.get("term", 0):
            held |= paused_contacts(far, me)
            if me in held or far["primary"] in held:
                return record_pause(sd, me, d, "higher term names a paused contact")
        if far and far.get("primary") not in blocked and far.get("term", 0) > d.get("term", 0):
            pf.write_text(json.dumps(far, ensure_ascii=False, indent=2), encoding="utf-8")
            events.append("adopted term %s primary %s" % (far["term"], far["primary"]))
            d = far
            st["miss"] = 0
    prim = d["primary"]
    paused = "node-b" in held
    if st.get("basis") != [me, prim, d["term"]]:
        st = {"basis": [me, prim, d["term"]], "miss": 0, "ok": {}}
    ok, dt = probe(prim, me, sim, paused)
    # NEED means consecutive measured failures of the same primary and term.
    st["miss"] = st.get("miss", 0) + 1 if ok is False else 0
    if ok is None:
        events.append("UNKNOWN direct primary observation")
    # degraded 成員連 3 次正常才回候選
    for name, m in d.get("members", {}).items():
        if name in held:
            st["ok"].pop(name, None)
            continue
        if name not in blocked and m.get("role") == "degraded" and name != prim:
            g, _ = probe(name, me, sim, paused)
            st["ok"][name] = st["ok"].get(name, 0) + 1 if g else 0
            if st["ok"][name] >= NEED:
                m["role"] = "standby"; m["note"] = "連 %d 次正常，%s 回到候選" % (NEED, now()); events.append("%s back to standby" % name)
                pf.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    decision = "PRIMARY_UNKNOWN" if ok is None else "HOLD"
    if st["miss"] >= NEED:
        ahead = []
        for cand in d.get("succession", []):
            if cand == me:
                break
            if cand != prim and d["members"].get(cand, {}).get("role") != "degraded":
                ahead.append(cand)
        # A paused higher-priority candidate has unknown availability.
        alive_ahead = [c for c in ahead if c in held or probe(c, me, sim, paused)[0] is not False]
        if me in d.get("succession", []) and d["members"].get(me, {}).get("role") == "standby" and not alive_ahead:
            old = {"primary": prim, "term": d["term"], "since": d["since"]}
            d.update({"primary": me, "term": d["term"] + 1, "since": now(), "previous": old,
                      "elected_by": "primary-lease 自動轉移（%s 連 %d 次偏離）" % (prim, st["miss"]),
                      "reason": "檢查書 node-shell-open：%s 開不了 shell；succession 前面沒有可用候選，%s 接任" % (prim, me)})
            d["members"].setdefault(prim, {})["role"] = "degraded"
            d["members"].setdefault(me, {})["role"] = "primary"
            pf.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
            st["miss"] = 0
            decision = "PROMOTED %s term %s" % (me, d["term"])
        else:
            decision = "WAIT_FOR %s" % ",".join(alive_ahead or ["(not in succession)"])
    (sd / "state.json").write_text(json.dumps(st))
    out = {"schema": "bh/primary-lease/v1", "observed_at": now(), "me": me, "primary": d["primary"], "term": d["term"],
           "probe_ok": ok, "probe_seconds": dt, "miss": st["miss"], "decision": decision, "events": events, "maintenance": sorted(blocked),
           "alerts": [] if ok or d["primary"] == me else [{"source": "primary-lease", "state": "PRIMARY %s miss %d/%d" % (prim, st["miss"], NEED), "pr": None, "head": None}]}
    if ok is None:
        out["alerts"] = [{"source": "primary-lease", "state": "UNKNOWN direct probe " + prim, "pr": None, "head": None}]
    (sd / "status.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
