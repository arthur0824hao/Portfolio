"""WB 首頁「清除」：刪掉所有 BH 節點上的 _to_delete（Portal-Heron 2026-12-06，Arthur 定案；按鈕本身就是授權）。

- GET  /api/purge/preview[?fresh=1]  各節點件數、大小、跳過項；連不上的節點 ok=false
- POST /api/purge/run                {expect:{節點: digest}}；arthur＋CSRF；背景跑，回 run_id
- GET  /api/purge/run/{run_id}       進度與結果（實刪件數、回收 bytes、失敗與備援）

節點清單：<WORK_ROOT>/.bh/config/purge-nodes.json（或 BH_PURGE_NODES），每台 WB 一份，自己那台 transport=local。
某節點刪不了（連不上、刪除失敗）→ 備援：寫刪除卡到 hot＋把同一批指令包成 blocked loom，等 Arthur 放行。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

AGENT = Path(__file__).resolve().parent.parent / "bh_purge_to_delete.py"
SCAN_TIMEOUT_S = 1000
PURGE_TIMEOUT_S = 3 * 3600
PREVIEW_TTL_S = 6 * 3600  # PO-Heron 12-10：原 300 秒，每次開首頁就重掃三台 _to_delete，壓垮 node-c 磁碟；改 6 小時，要新的按「重新盤點」
RUN_ID_RE = re.compile(r"^purge-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _nodes(work_root: Path) -> list[dict[str, Any]]:
    p = Path(os.environ.get("BH_PURGE_NODES", "").strip() or work_root / ".bh/config/purge-nodes.json")
    try:
        nodes = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail="節點清單讀不到：" + str(p)) from exc
    ok = []
    for n in nodes if isinstance(nodes, list) else []:
        if (isinstance(n, dict) and NAME_RE.match(str(n.get("name", ""))) and n.get("transport") in ("local", "ssh")
                and isinstance(n.get("roots"), list) and n["roots"]):
            if n["name"].lower() == "node-b" or any("/nas" in r.lower() for r in n["roots"]):
                continue  # retired for routine work, including fallback jobs
            ok.append(n)
    if not ok:
        raise HTTPException(status_code=503, detail="節點清單是空的")
    return ok


def _state_dir(work_root: Path) -> Path:
    raw = os.environ.get("BH_PURGE_STATE", "").strip()
    return Path(raw) if raw else work_root / ".bh/sentinel-state/workbench-observations/purge"


def _call(node: dict[str, Any], args: list[str], timeout: int) -> dict[str, Any]:
    """在節點上跑代理程式。local 直接跑；ssh 把程式從 stdin 餵過去（不用先部署到對方）。"""
    roots = ",".join(node["roots"])
    full = [*args, "--roots", roots] + (["--home-only"] if node.get("home_only") else []) + (
        ["--expect-host", node["hostname"]] if node.get("hostname") else [])
    if node["transport"] == "local":
        cmd, stdin = [sys.executable, str(AGENT), *full], None
    else:
        host = node.get("ssh_host") or node["name"]
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15", host,
               node.get("python", "python3"), "-", *full]
        stdin = AGENT.read_text(encoding="utf-8")
    t0 = time.monotonic()
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "unreachable": True, "error": f"{timeout} 秒內沒有回應"}
    except OSError as e:
        return {"ok": False, "unreachable": True, "error": str(e)}
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        err = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [f"exit {p.returncode}"]
        return {"ok": False, "unreachable": p.returncode == 255, "error": err[0][:300]}
    out["elapsed_s"] = round(time.monotonic() - t0, 1)
    return out


def _summary(name: str, s: dict[str, Any]) -> dict[str, Any]:
    if "dirs" not in s:
        return {"name": name, "ok": False, "unreachable": s.get("unreachable", False), "error": s.get("error", "不明")}
    return {"name": name, "ok": True, "host": s.get("node"), "items": s["items"], "bytes": s["bytes"],
            "skipped": s["skipped"], "no_dest": s["no_dest"], "partial": s["partial"], "pending": s.get("pending", 0), "discovery_partial": s.get("discovery_partial", False), "digest": s["digest"],
            "problems": s["problems"], "excluded_count": s.get("excluded_count", 0), "held": s.get("held", [])[:20], "scanned_at": s["scanned_at"], "elapsed_s": s.get("elapsed_s"),
            "dirs": [{"path": d["path"], "items": len(d["items"]), "bytes": d["bytes"],
                      "skipped": d["skipped"][:20]} for d in s["dirs"] if d["items"] or d["skipped"]]}


# ── 備援：刪除卡＋blocked loom（形狀照 Harness CONTRACTS/BLOCKED-LOOM v1.2，以 PO-Heron r1697 包為範本）──
LOOM_DIR = Path(__file__).resolve().parent.parent / "purge_loom"   # sensor.py 範本
WRITER = "Portal-Heron"

STAGE_PY = """import json, os, socket, subprocess
from pathlib import Path
w = Path(os.environ.get('WEAVE_ROOT', '.')).resolve()
c = json.loads((w / 'payload/config.json').read_text())
code = (w / 'scripts/remote.py').read_text(encoding='utf-8')
if socket.gethostname().lower().split('.')[0] == c['host']:
    p = subprocess.run(['python3', '-'], input=code, capture_output=True, text=True, timeout=c['timeout'])
else:
    p = subprocess.run(['ssh', '-o', 'BatchMode=yes', c['ssh_host'], 'python3', '-'], input=code, capture_output=True, text=True, timeout=c['timeout'])
try:
    r = json.loads(p.stdout.strip().splitlines()[-1])
except Exception:
    r = {'state': 'FAIL', 'stdout': p.stdout[-800:]}
r['transport_returncode'] = p.returncode; r['stderr_tail'] = p.stderr[-600:]
o = w / 'results/E1'; o.mkdir(parents=True, exist_ok=True)
(o / 'RESULT.json').write_text(json.dumps(r, ensure_ascii=False) + '\\n')
print(json.dumps({k: r.get(k) for k in ('state', 'deleted', 'freed_bytes', 'transport_returncode')}, ensure_ascii=False)); raise SystemExit(0 if r.get('state') == 'PASS' else 1)
"""


def _remote_py(node: dict[str, Any], run_id: str) -> str:
    src = AGENT.read_text(encoding="utf-8")
    cut = src.rindex('if __name__ == "__main__":')
    host = node.get("hostname") or node["name"]
    return src[:cut] + f"""
# ── blocked loom 放行時執行：{node['name']} 上全部 _to_delete（Arthur 2026-12-06 16:50 定案）
ROOTS, HOME_ONLY, HOST, RUN_ID = {json.dumps(node["roots"])}, {bool(node.get("home_only"))}, {json.dumps(host)}, {json.dumps(run_id + "-loom")}
if socket.gethostname().split(".")[0] != HOST:
    print(json.dumps({{"state": "FAIL", "error": "主機名稱不符：" + socket.gethostname()}}, ensure_ascii=False)); sys.exit(1)
_r = purge([os.path.expanduser(x) for x in ROOTS], HOME_ONLY, "", RUN_ID)
_r.pop("done", None)
print(json.dumps(dict(_r, state="PASS" if _r.get("ok") else "FAIL"), ensure_ascii=False))
sys.exit(0 if _r.get("ok") else 1)
"""


def _build_loom(node: dict[str, Any], run_id: str, why: str, planned: dict[str, Any] | None) -> tuple[str, bytes]:
    import hashlib
    import io
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    slug = f"wb-purge-{node['name']}"
    name = f"{WRITER}-{run_id[6:21]}-{slug}"
    rid = f"{WRITER}.{run_id}.{slug}"
    J = lambda o: json.dumps(o, ensure_ascii=False, indent=2) + "\n"
    host = node.get("hostname") or node["name"]
    items = (planned or {}).get("items")
    size = (planned or {}).get("bytes")
    files = {
        "LOOM.json": J({"request_id": rid, "effect_id": rid + ":apply", "plan_ref": "WB/purge/" + run_id, "writer": WRITER,
                        "schema": "bh/loom/v2", "threads": [], "nodes": [
                            {"id": "E1", "kind": "motor", "depends_on": [], "catches": ["ON_RUNTIME_ERROR"],
                             "executor": {"argv": ["python3", "scripts/stage.py"]}, "outputs": ["results/E1/RESULT.json"],
                             "timeout_seconds": 3 * 3600},
                            {"id": "P1", "kind": "sensor", "depends_on": ["E1"], "catches": ["ON_RUNTIME_ERROR"],
                             "executor": {"argv": ["python3", "scripts/sensor.py"]},
                             "outputs": ["results/P1/RESULT.json", "results/P1/PRODUCT-OUTCOME.json"], "timeout_seconds": 300}]}),
        "PACKAGE.json": J({"request_id": rid, "effect_id": rid + ":apply", "plan_ref": "WB/purge/" + run_id, "writer": WRITER,
                           "schema": "bh/package/v2", "no_replay": True, "owner_goose": WRITER, "source_goose": WRITER,
                           "read_set": ["payload/input.json", "payload/config.json"],
                           "allowed_write_paths": [f"Work@{node['name']}:{r}/**/_to_delete*/" for r in node["roots"]] +
                                                  [f"Work@{node['name']}:{r}/**/History/METABOLISM.jsonl" for r in node["roots"]],
                           "authority": "Arthur 2026-12-06 16:50：WB 首頁清除按鈕即授權；按鈕這次在這台刪不了，照 CONTRACTS/BLOCKED-LOOM 打包"}),
        "WEAVE.json": J({"request_id": rid, "effect_id": rid + ":apply", "plan_ref": "WB/purge/" + run_id, "writer": WRITER,
                         "schema": "bh/weave/v2", "owner_goose": WRITER, "source_goose": WRITER,
                         "origin_package": name + ".zip", "return_package": "ret-" + name + ".zip",
                         "fabrics": [{"id": "owned-action", "scenes": [{"id": "execute-readback", "beats": ["E1", "P1"]}]}],
                         "machines": [{"id": "node-a", "route": "local-wsl", "work_root": "~/Work"}]}),
        "PLAYBOOK.json": J({"schema": "bh/weave-playbook/v1", "beats": [
            {"id": "E1", "goal": f"在 {node['name']} 刪掉全部 _to_delete（跳過 PENDING／DO-NOT-DELETE、封存與 trash 內的；每件先補 History 再刪）"},
            {"id": "P1", "goal": "讀回：remote 輸出 PASS，回報實刪件數與回收 bytes"}]}),
        "THREAD-INTENTS.json": "[]\n",
        "payload/config.json": J({"effect_id": rid + ":apply", "host": host, "ssh_host": node.get("ssh_host") or node["name"],
                                  "name": name, "remote_python": "python3", "request_id": rid, "timeout": 3 * 3600,
                                  "product": f"{node['name']} 上的 _to_delete 清空，實刪件數與 bytes 有回執",
                                  "scope": "只刪 _to_delete 的子項；PENDING／DO-NOT-DELETE、trash／archive／vault-cold／Harness revisions 不動",
                                  "work_root": node["roots"][0]}),
        "payload/input.json": json.dumps({"request_id": rid}) + "\n",
        "scripts/stage.py": STAGE_PY,
        "scripts/sensor.py": (LOOM_DIR / "sensor.py").read_text(encoding="utf-8"),
        "scripts/remote.py": _remote_py(node, run_id),
        "BLOCKED.json": J({"schema": "bh/blocked-loom/v1", "seat": WRITER, "request_id": rid, "effect_id": "NOT_STARTED",
                           "block_kind": "WB 清除在這台沒刪成（GLOBAL〈代謝＝四步〉(4) fallback）",
                           "blocked_action": f"刪除 {node['name']} 上全部 _to_delete（預覽時 {items if items is not None else '?'} 件、{size if size is not None else '?'} bytes）",
                           "block_message_raw": why[:2000], "tool_tried": "WB /api/purge/run " + run_id,
                           "purpose": "Arthur 2026-12-06 16:50「在WB的首頁做一顆\"清除\"按鈕 按下去就會刪掉所有to_delete資料夾;fallback機制是你們寫刪除卡到hot+blocked_loom」",
                           "destination": ", ".join(f"Work@{node['name']}:{r}" for r in node["roots"]),
                           "rollback": "無（永久刪除）；每件刪前已在該部位 History/METABOLISM.jsonl 記原件、sha256、內容去處",
                           "no_replay": True, "created_at": _now()}),
        "README.md": (f"- WB 清除這次在 {node['name']} 沒刪成，這包是同一件事的備援。\n"
                      f"- 放行就刪 {node['name']} 上全部 _to_delete（PENDING、DO-NOT-DELETE、封存與 trash 內的不動），每件先記 History。\n"
                      "- 不可回退；不想刪就把包留在 blocked-looms。\n"),
    }
    man = {"schema": "bh/manifest/v1", "files": {}}
    for n in sorted(files):
        bb = files[n].encode("utf-8")
        man["files"][n] = {"bytes": len(bb), "sha256": hashlib.sha256(bb).hexdigest()}
    files["MANIFEST.json"] = J(man)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in sorted(files):
            z.writestr(n, files[n])
    data = buf.getvalue()
    return f"{name}-{hashlib.sha256(data).hexdigest()[:12]}.zip", data


def _card(hot: Path, run_id: str, packs: list[tuple[str, dict[str, Any], str, dict[str, Any] | None]]) -> Path:
    tz = timezone.utc if not os.environ.get("TZ") else None
    local = datetime.now(tz).astimezone()
    title = f"被擋 loom｜{WRITER} {len(packs)} 件（{local:%m-%d %H}）"
    lines = []
    diagnostics = []
    for i, (zname, node, why, planned) in enumerate(packs, 1):
        size = (planned or {}).get("bytes")
        human = f"{size / 1e9:.1f} GB" if isinstance(size, int) else "大小未知"
        items = (planned or {}).get("items", "?")
        lines.append(f"{i}. {node['name']} 的待刪資料夾清除失敗（預覽 {items} 件，{human}）。")
        technical = " ".join(why.split())[:90]
        diagnostics.append(
            f"- {node['name']}：{technical}。備用執行包 `Work@{os.uname().nodename.split('.')[0]}:.bh/Loom&Weave/blocked-looms/{zname}`。"
        )
    body = "\n".join([
        "---", '編號: ""', f"工作包: {title}", "欄: Ready", "類: Human", "Domain: BH", "分類: action", "常駐: false",
        "選擇: []", '其他: ""', "Owner: Arthur", "管理 PO: PO-Heron", f"writer: {WRITER}", "executor: Weaver", "已審核: []",
        f'來源: "WB 清除 {run_id}；Arthur 12-06 16:50 刪除流程"', 'WPT: ""', "上層: []", "子項: []", "依賴: []", "被依賴: []", f"建立時間: {local:%Y-%m-%d %H:%M}", f"更新: {local:%Y-%m-%d %H:%M}", 'notion: ""', "---", "",
        f"# {title}", "", "## 最新", "", *lines, "",
        "已查：工作台已記錄這次的預覽和清除結果。", "",
        "## 目前", "", "沒有。", "",
        "## 回答", "",
        "狀態：備用執行包等待放行。",
        "放行方式：把備用執行包移到 `Loom&Weave/` 根目錄。執行後無法還原。",
        "若決定保留資料，在「其他」寫「不放」，執行包留在原處。", "",
        "其他：", "```meta-bind", "INPUT[textArea:其他]", "```", "",
        "## machine", "", f"- 結果回條：`/api/purge/run/{run_id}`。", *diagnostics, "",
        "## 歷史", "", f"- {local:%m-%d %H:%M} 工作台記錄清除失敗。", ""])
    p = hot / f"{title}.md"
    p.write_text(body, encoding="utf-8")
    return p


def _fallback(work_root: Path, run_id: str, failed: list[tuple[dict[str, Any], str, dict[str, Any] | None]]) -> dict[str, Any]:
    hot = Path(os.environ.get("BH_PURGE_HOT", "").strip() or work_root / "Obsidian/Main/human/hot")
    blocked = Path(os.environ.get("BH_PURGE_BLOCKED", "").strip() or work_root / ".bh/Loom&Weave/blocked-looms")
    out: dict[str, Any] = {"looms": {}, "errors": []}
    packs = []
    for node, why, planned in failed:
        try:
            zname, data = _build_loom(node, run_id, why, planned)
            blocked.mkdir(parents=True, exist_ok=True)
            (blocked / zname).write_bytes(data)
            out["looms"][node["name"]] = str(blocked / zname)
            packs.append((zname, node, why, planned))
        except OSError as e:
            out["errors"].append(f"{node['name']} 打包失敗：{e}")
    if packs:
        try:
            hot.mkdir(parents=True, exist_ok=True)
            out["card"] = str(_card(hot, run_id, packs))
        except OSError as e:
            out["errors"].append("刪除卡寫不進去：" + str(e))
    return out


# ── p1207-purgeguard：程式碼跟部署清單不符就不准清除（Portal-Finch 12-07；r1692 換樹把清除修正蓋掉的教訓）──
CODE_ROOT = Path(__file__).resolve().parents[5]
SENSOR_STALE_S = 300


def _manifest_path() -> Path:
    return Path(os.environ.get("BH_DEPLOY_MANIFEST", "").strip() or CODE_ROOT / "DEPLOY-MANIFEST.json")


def _sensor_path() -> Path:
    raw = os.environ.get("BH_PURGE_SENSOR_STATUS", "").strip()
    state = Path.home()/".local/state/bh/purge-manifest"
    if os.uname().nodename.lower().split(".")[0]=="node-c":
        state /= "node-c"
    return Path(raw) if raw else state/"status.json"


def _sha256(path: Path) -> str | None:
    import hashlib
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _guard() -> dict[str, Any]:
    """{ok, bad[], why, sensor}: ok only when every file listed in DEPLOY-MANIFEST.json matches here and the
    sensor (if it has reported in the last SENSOR_STALE_S seconds) saw no mismatch on any node."""
    try:
        manifest = json.loads(_manifest_path().read_text(encoding="utf-8"))
        files = manifest["files"]
        if not isinstance(files, dict) or not files:
            raise ValueError("files empty")
    except (OSError, ValueError, KeyError, TypeError):
        return {"ok": False, "bad": [], "why": "部署清單 DEPLOY-MANIFEST.json 讀不到或格式不對", "sensor": None}
    bad = [rel for rel, spec in sorted(files.items())
           if not isinstance(spec, dict) or _sha256(CODE_ROOT / rel) != spec.get("sha256")]
    sensor = None
    try:
        s = json.loads(_sensor_path().read_text(encoding="utf-8"))
        age = time.time() - float(s.get("checked_epoch", 0))
        sensor = {"checked_at": s.get("checked_at"), "stale": age > SENSOR_STALE_S,
                  "mismatches": s.get("mismatches", []), "unreachable": s.get("unreachable", [])}
        import hashlib
        pinned=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()
        if (not 0 <= age <= SENSOR_STALE_S or s.get("host") != os.uname().nodename.lower().split(".")[0]
                or s.get("manifest_sha256")!=pinned):
            bad.append("檢查已逾時或來源不符")
        else:
            rows={(x["node"],x["path"]):x.get("got") for x in s["files"]}
            for node in ("node-c","node-a"):
                for rel,spec in files.items():
                    if not spec.get("sha256") or rows.get((node,rel))!=spec["sha256"]:
                        bad.append(node+":"+rel)
            bad += [f"{m.get('node')}:{m.get('path')}" for m in s.get("mismatches", [])]
    except (OSError, ValueError, TypeError, AttributeError,KeyError):
        bad.append("無有效檢查紀錄")
    why = "" if not bad else "程式跟部署清單不符：" + "、".join(bad[:6]) + "；清除先停用，等部署修好"
    return {"ok": not bad, "bad": bad, "why": why, "sensor": sensor}


def create_purge_router(work_root: Path, require_login: Callable, require_admin: Callable,
                        ensure_write_enabled: Callable) -> APIRouter:
    work_root = Path(work_root).resolve()
    router = APIRouter()
    nostore = {"Cache-Control": "no-store"}
    cache: dict[str, Any] = {}
    lock = threading.Lock()
    running: dict[str, str] = {}

    def rescan() -> None:
        try:
            nodes = _nodes(work_root)
            with ThreadPoolExecutor(max_workers=len(nodes)) as ex:
                res = list(ex.map(lambda n: _call(n, ["scan"], SCAN_TIMEOUT_S), nodes))
            value = {"at": _now(), "nodes": [_summary(n["name"], r) for n, r in zip(nodes, res)]}
            value["total"] = {"items": sum(n.get("items", 0) for n in value["nodes"]),
                              "bytes": sum(n.get("bytes", 0) for n in value["nodes"]),
                              "unreachable": [n["name"] for n in value["nodes"] if not n["ok"]]}
            with lock:
                cache.update(at=value["at"], mono=time.monotonic(), value=value)
        finally:
            with lock:
                cache["scanning"] = False

    def preview(fresh: bool) -> dict[str, Any]:
        with lock:
            stale = not cache.get("at") or time.monotonic() - cache["mono"] >= PREVIEW_TTL_S
            start = fresh and not cache.get("scanning") and not running.get("run")
            if start:
                cache["scanning"] = True
                cache["scan_started"] = _now()
            value = dict(cache.get("value") or {"at": None, "nodes": [], "total": {"items": 0, "bytes": 0, "unreachable": []}})
            value["scanning"] = bool(cache.get("scanning"))
            value["stale"] = stale
            value["guard"] = _guard()  # p1207-purgeguard
            value["scan_started"] = cache.get("scan_started")
        if start:
            _nodes(work_root)  # 清單壞了就直接回錯
            threading.Thread(target=rescan, daemon=True).start()
        return value

    def job_path(run_id: str) -> Path:
        return _state_dir(work_root) / f"{run_id}.json"

    def save(run_id: str, job: dict[str, Any]) -> None:
        p = job_path(run_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name("." + p.name + ".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)

    def worker(run_id: str, job: dict[str, Any], nodes: list[dict[str, Any]], expect: dict[str, str]) -> None:
        def one(n: dict[str, Any]) -> None:
            st = job["nodes"][n["name"]]
            planned = st.get("planned")
            if n["name"] not in expect:
                st.update(state="failed", error="這台在預覽時連不上，沒有可對的 digest")
            else:
                r = _call(n, ["purge", "--expect", expect[n["name"]], "--run-id", run_id], PURGE_TIMEOUT_S)
                if r.get("changed"):
                    st.update(state="changed", error="預覽之後內容變了，這台沒刪；請重新整理再按一次",
                              rescan=_summary(n["name"], r["scan"]) if r.get("scan") else None)
                elif "deleted" in r:
                    st.update(state="done" if r["ok"] else "partial", deleted=r["deleted"],
                              freed_bytes=r["freed_bytes"], failed=r["failed"][:50], skipped=r["skipped"])
                else:
                    st.update(state="failed", error=r.get("reason") or r.get("error", "不明"),
                              unreachable=r.get("unreachable", False))
            if st["state"] in ("failed", "partial"):
                st["why"] = st.get("error") or f"{len(st.get('failed', []))} 件刪不掉：" + "；".join(
                    f["reason"] for f in st.get("failed", [])[:2])
            save(run_id, job)

        with ThreadPoolExecutor(max_workers=len(nodes)) as ex:
            list(ex.map(one, nodes))
        bad = [(n, job["nodes"][n["name"]]["why"], job["nodes"][n["name"]].get("planned"))
               for n in nodes if job["nodes"][n["name"]].get("why")]
        if bad:
            job["fallback"] = _fallback(work_root, run_id, bad)
        job["finished_at"] = _now()
        job["state"] = "finished"
        job["deleted"] = sum(s.get("deleted", 0) for s in job["nodes"].values())
        job["freed_bytes"] = sum(s.get("freed_bytes", 0) for s in job["nodes"].values())
        save(run_id, job)
        with lock:
            running.pop("run", None)
            cache.pop("value", None)
            cache.pop("mono", None)
            cache.pop("at", None)

    @router.get("/api/purge/preview")
    def purge_preview(request: Request, fresh: int = 0):
        require_admin(request)
        return JSONResponse(preview(bool(fresh)), headers=nostore)

    @router.post("/api/purge/run")
    async def purge_run(request: Request):
        require_admin(request)
        ensure_write_enabled(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="要 JSON") from exc
        expect = body.get("expect") if isinstance(body, dict) else None
        if not isinstance(expect, dict) or not all(isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)
                                                   for k, v in expect.items()):
            raise HTTPException(status_code=400, detail="expect 格式不對")
        nodes = _nodes(work_root)
        guard = _guard()  # p1207-purgeguard
        if not guard["ok"]:
            raise HTTPException(status_code=409, detail="清除已停用：" + guard["why"])
        if cache.get("scanning"):
            raise HTTPException(status_code=409, detail="還在盤點，等盤點完再按")
        pv = cache.get("value") or {"nodes": []}
        planned = {n["name"]: n for n in pv["nodes"] if n.get("ok")}
        with lock:
            if (not expect or cache.get("scanning") or pv is not cache.get("value") or not cache.get("at")
                    or time.monotonic()-cache["mono"] >= PREVIEW_TTL_S
                    or expect != {name:r["digest"] for name,r in planned.items()}
                    or {n["name"] for n in nodes} != {n["name"] for n in pv["nodes"]}):
                raise HTTPException(status_code=409,detail="盤點已變動或不完整，請重新盤點")
            if running.get("run"):
                raise HTTPException(status_code=409, detail="已經有一次清除在跑：" + running["run"])
            run_id = "purge-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            running["run"] = run_id
        job = {"run_id": run_id, "state": "running", "started_at": _now(),
               "by": getattr(request.state, "username", None),
               "nodes": {n["name"]: {"state": "running", "planned": planned.get(n["name"]) and
                                     {"items": planned[n["name"]]["items"], "bytes": planned[n["name"]]["bytes"]}}
                         for n in nodes}}
        save(run_id, job)
        threading.Thread(target=worker, args=(run_id, job, nodes, expect), daemon=True).start()
        return JSONResponse({"ok": True, "run_id": run_id}, headers=nostore)

    @router.get("/api/purge/run/{run_id}")
    def purge_status(run_id: str, request: Request):
        require_admin(request)
        if not RUN_ID_RE.match(run_id):
            raise HTTPException(status_code=400, detail="run_id 格式不對")
        try:
            return JSONResponse(json.loads(job_path(run_id).read_text(encoding="utf-8")), headers=nostore)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="沒有這次清除") from exc

    return router
