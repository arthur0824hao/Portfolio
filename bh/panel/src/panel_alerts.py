"""Panel 報警來源（PO-Heron r1660）。
Arthur 12-03（Study-Heron fd7fae2ca655 轉）：「先 去CAS一次 把sensor做好 如果有報警要顯示在 llm的panel上面」；
（71c191bdd885 轉）：「之前是因為llm根本沒在管cI結果 然後我的email被轟炸」→ 只印在 panel，不經任何會寄信給 Arthur 的通道。
來源登記在 .bh/config/panel-alert-sources.json：每個來源一個機器可讀狀態檔（含 schema、observed_at、alerts[]）。
本機沒有就讀主節點（.bh/Thread/.cluster/PRIMARY.json）同路徑；讀不到、格式不符、逾時、清單沒讀到都印 UNVERIFIED，不當成沒有報警。"""
import datetime, json, os, shlex, subprocess, time
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
CFG = WORK / ".bh/config/panel-alert-sources.json"


def _primary():
    try:
        return json.loads((WORK / ".bh/Thread/.cluster/PRIMARY.json").read_text(encoding="utf-8"))["primary"]
    except (OSError, ValueError, KeyError):
        return None


def _read(rel, peers):
    p = WORK / rel
    if p.exists():
        return p.read_text(encoding="utf-8"), "local"
    pr = _primary()
    root = (peers or {}).get(pr) if pr else None
    if not root:
        return None, "missing-local"
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", pr,
                            "cat " + shlex.quote(root.rstrip("/") + "/" + rel)], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "ssh:" + pr + ":" + type(e).__name__
    if r.returncode:
        return None, "ssh:" + pr + ":rc" + str(r.returncode)
    return r.stdout.decode("utf-8", "replace"), "ssh:" + pr


def _epoch(ts):
    try:
        return datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def collect(seat, peers=None, now=None):
    now = time.time() if now is None else now
    out = {"schema": "bh/panel-alerts/v1", "sources": [], "alerts": [], "unverified": []}
    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        out["unverified"].append({"source": None, "why": "CONFIG_UNREADABLE", "detail": type(e).__name__})
        return out
    for s in cfg.get("sources", []):
        aud = s.get("audience", "all")
        if aud != "all" and seat not in aud:
            continue
        text, via = _read(s["path"], peers)
        if text is None:
            out["unverified"].append({"source": s["id"], "why": "MISSING", "via": via}); continue
        try:
            d = json.loads(text)
        except ValueError:
            out["unverified"].append({"source": s["id"], "why": "UNREADABLE", "via": via}); continue
        if d.get("schema") != s["schema"]:
            out["unverified"].append({"source": s["id"], "why": "SCHEMA_MISMATCH", "got": d.get("schema")}); continue
        t = _epoch(d.get("observed_at"))
        if t is None or now - t > s.get("stale_minutes", 60) * 60:
            out["unverified"].append({"source": s["id"], "why": "STALE", "observed_at": d.get("observed_at")})
        if d.get("inventory_fresh") is False:
            out["unverified"].append({"source": s["id"], "why": "INVENTORY_NOT_FRESH"})
        alerts = [dict(a, origin=a.get("source"), source=s["id"]) for a in d.get("alerts", []) if isinstance(a, dict)]
        out["alerts"].extend(alerts)
        out["sources"].append({"id": s["id"], "via": via, "observed_at": d.get("observed_at"), "alerts": len(alerts)})
    return out


def print_panel(res):
    for u in res["unverified"]:
        print("PANEL_ALERT_SOURCE UNVERIFIED", json.dumps(u, ensure_ascii=False))
    rows = {}
    for a in res["alerts"]:
        key = (a["source"], a.get("pr"), str(a.get("head") or "")[:12])
        rows.setdefault(key, []).append(str(a.get("origin") or "?") + ":" + str(a.get("state")))
    for (src, pr, head), states in sorted(rows.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        print("PANEL_ALERT", src, ("#" + str(pr)) if pr not in (None, "") else "(全局)", head or "-", "+".join(states))
    if not res["alerts"] and not res["unverified"]:
        print("PANEL_ALERTS 0（" + "、".join(s["id"] for s in res["sources"]) + "）")
