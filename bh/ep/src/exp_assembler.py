"""WB 實驗組裝台（Portal-Heron 2026-12-06）。

- GET  /portal/exp-assembler            頁面（static/exp-assembler.html）
- GET  /api/exp-assembler/components    組件正本（static/exp-assembler-components.json；ModelFoundry 共用）
- GET  /api/exp-assembler/gate?segment= 對該抽段對應的實驗包實跑 speechb_pack_gate.py，回實際段數
- GET  /api/exp-assembler/facts            組件對應實驗的真實狀態、進度、預估與實際耗時、GPU 記憶體
- GET  /api/exp-assembler/experiments     列出 EP 實驗目錄裡可匯入的實驗
- GET  /api/exp-assembler/import?experiment= 把既有實驗拆回四區插槽（附每格的依據）
- POST /api/exp-assembler/submit        伺服器端重驗相容表＋重跑建包檢查，寫一份「草稿」實驗包

送出只寫草稿，不起跑、不寫進 EP 的 experiments/：草稿要 Study 確認後再搬（node-c 對
experiments/ 沒有寫入權限，這也是刻意的邊界）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

SCHEMA = "bh/exp-assembler-components/v1"
DRAFT_SCHEMA = "bh/exp-assembler-draft/v1"
DEFAULT_EXP_ROOT = "<WORK_ROOT>/Study/GNN/FraudDetect/Experiment/experiments"
GATE_TIMEOUT_S = 120
FS_TIMEOUT_S = 15
# 實驗目錄在 node-x 的 nfs4 hard mount 上：nas 卡住時讀檔會進 D-state、殺不掉。
# 所有讀 BH_EXP_ROOT 的動作都丟到這個小池子裡並設逾時，request 不會跟著卡死；池子只有 4 條，卡住也不會無限長。
_FS_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="exp-asm-fs")


def bounded(fn: Callable[..., Any], *args: Any, timeout: float | None = None) -> Any:
    timeout = FS_TIMEOUT_S if timeout is None else timeout
    fut = _FS_POOL.submit(fn, *args)
    try:
        return fut.result(timeout=timeout)
    except FutTimeout as exc:
        raise HTTPException(status_code=504, detail=f"實驗目錄 {timeout:.0f} 秒沒回應（node-x 可能卡住）") from exc
SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
LN = {"en": "英文", "zh": "中文"}
_DATA_COPY = ("dataset_manifest.json", "feature_manifest.json", "split_manifest.json")


def _static_root(work_root: Path) -> Path:
    # 跟著程式走：node-c 的 WB 從 wb-source 跑，WORK_ROOT 卻是 ~/Work（PO-Heron 12-06 17:24 讀回）
    here = Path(__file__).resolve().parent.parent.parent / "static"  # routes → backend → website/static
    return here if here.is_dir() else work_root / ".bh/Workbench/website/static"


def _components_path(work_root: Path) -> Path:
    raw = os.environ.get("BH_EXP_ASM_COMPONENTS", "").strip()
    return Path(raw) if raw else _static_root(work_root) / "exp-assembler-components.json"


def _exp_root() -> Path:
    return Path(os.environ.get("BH_EXP_ROOT", "").strip() or DEFAULT_EXP_ROOT)


def _gate_script(work_root: Path) -> Path:
    raw = os.environ.get("BH_PACK_GATE", "").strip()
    return Path(raw) if raw else work_root / ".bh/scripts/study/speechb_pack_gate.py"


def _ep_root(work_root: Path) -> Path:
    raw = os.environ.get("BH_EP_ROOT", "").strip()
    return Path(raw) if raw else work_root / "Project/ExperimentPipeline"


def _ep_python() -> str:
    raw = os.environ.get("BH_EP_PYTHON", "").strip()
    if raw:
        return raw
    for cand in (Path.home() / "miniconda3/envs/gnn_fraud/bin/python", Path(sys.executable)):
        if cand.is_file():
            return str(cand)
    return sys.executable


def ep_validate(work_root: Path, yaml_path: Path) -> dict[str, Any]:
    """用 EP 自己的 gene 驗證（ep experiment validate --json）。EP 不在就回 skipped，不擋草稿。"""
    ep = _ep_root(work_root)
    if not (ep / "ep/cli/ep.py").is_file():
        return {"ran": False, "reason": f"主機上沒有 EP（{ep}）"}
    try:
        proc = subprocess.run([_ep_python(), "-m", "ep.cli.ep", "experiment", "validate", "--path", str(yaml_path), "--json"],
                              cwd=str(ep), capture_output=True, text=True, timeout=40)
    except subprocess.TimeoutExpired:
        return {"ran": False, "reason": "EP validate 超過 40 秒"}
    try:
        out = json.loads(proc.stdout[proc.stdout.find("{"):]) if "{" in proc.stdout else None
    except json.JSONDecodeError:
        out = None
    if not isinstance(out, dict):
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["沒有輸出"]
        return {"ran": False, "reason": "EP validate 輸出看不懂：" + tail[0][:200], "exit": proc.returncode}
    return {"ran": True, "ok": bool(out.get("ok")), "errors": out.get("errors") or [], "warnings": out.get("warnings") or [],
            "exit": proc.returncode}


def ep_intake_entry(exp: dict[str, Any], exp_id: str, lineage: dict[str, Any] | None) -> dict[str, Any]:
    """ready_register／register_experiment 吃的那一筆（欄位照 ep/engine/experiment_registration.py）。"""
    lc = exp.get("launch_contract") or {}
    return {"name": exp_id,
            "script": f"experiments/{exp_id}/{exp.get('train_script') or 'scripts/train.py'}",
            "description": "實驗組裝台送出" + (f"（改自 {lineage['experiment_id']}）" if lineage else ""),
            "priority": "normal",
            "parent_experiment": lineage["experiment_id"] if lineage else None,
            "role": "assembler",
            "memory_contract": exp.get("memory_contract"),
            "expected_artifacts": exp.get("expected_artifacts"),
            "target_node_type": lc.get("target_node_type"),
            "launch_contract": lc or None}


def _draft_root(work_root: Path) -> Path:
    raw = os.environ.get("BH_EXP_ASM_DRAFTS", "").strip()
    return Path(raw) if raw else work_root / ".bh/sentinel-state/workbench-observations/exp-assembler/drafts"


def load_components(work_root: Path) -> dict[str, Any]:
    try:
        c = json.loads(_components_path(work_root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail="組件正本讀不到") from exc
    if not isinstance(c, dict) or c.get("schema") != SCHEMA:
        raise HTTPException(status_code=503, detail="組件正本格式不對")
    return c


# ── 相容表（與頁面 check() 同一套規則；伺服器端以這份為準）────────────────────
class Assembly:
    def __init__(self, c: dict[str, Any], pick: dict[str, Any]):
        self.c, self.pick = c, pick
        self.by_id = {x["id"]: x for x in c["items"]}

    def lang(self) -> str | None:
        return (self.by_id.get(self.pick.get("dataset") or "") or {}).get("tags", {}).get("lang")

    def check(self, it: dict[str, Any]) -> tuple[str, str]:
        p, redo = self.pick, self.c.get("redo", {})
        for k, nm in (it.get("needs_slot") or {}).items():
            v = p.get(k)
            if not v or v == "sf-none" or (not v.startswith("new:") and self.check(self.by_id[v])[0] != "ok"):
                return "miss", f"缺上游：前處理的「{nm}」沒有可用的一份"
        need = it.get("needs_lang")
        if need and self.lang() and need != self.lang():
            return "off", f"這是{LN.get(need, need)}的，資料集是{LN.get(self.lang(), self.lang())}"
        for r in self.c.get("rules", []):
            (ws, wi), = r["when"].items()
            t = r["then"]
            if ws != it["slot"] and p.get(ws) == wi and t["slot"] == it["slot"] and (
                    ("only" in t and it["id"] not in t["only"]) or it["id"] in t.get("not", [])):
                return "off", r["why"]
        st = []
        for k, v in (it.get("trained_on") or {}).items():
            if k == "lang":
                if self.lang() and self.lang() != v:
                    st.append(f"訓練用的是{LN.get(v, v)}資料")
            elif p.get(k) and p[k] != v:
                st.append(("當初用的是" if it["slot"] in redo else "訓練時配的是") + self.by_id[v]["label"])
        return ("bad", f"需{redo.get(it['slot'], '重訓')}：" + "；".join(st)) if st else ("ok", "")

    def problems(self) -> list[str]:
        out = []
        for slot, name in self.c["slots"].items():
            v = self.pick.get(slot)
            if not v:
                out.append(f"{name}：沒裝")
            elif v.startswith("new:"):
                if v != "new:" + slot or slot not in self.c.get("newcost", {}):
                    out.append(f"{name}：這格不能新訓")
            elif v not in self.by_id or self.by_id[v]["slot"] != slot:
                out.append(f"{name}：沒有 {v} 這個組件")
            else:
                s, why = self.check(self.by_id[v])
                if s != "ok":
                    out.append(f"{name}：{why}")
        return out


# ── 建包檢查 ───────────────────────────────────────────────────────────────
_gate_cache: dict[tuple, dict[str, Any]] = {}
_gate_lock = threading.Lock()


def _pack_dir(item: dict[str, Any]) -> Path:
    exp = item.get("pack_experiment") or ""
    if not SAFE_ID.match(exp):
        raise HTTPException(status_code=409, detail="這個抽段沒有對應的實驗包")
    d = _exp_root() / exp
    if not (d / "data/dataset_manifest.json").is_file():
        raise HTTPException(status_code=503, detail=f"讀不到實驗包 {exp}")
    return d


def run_gate(work_root: Path, c: dict[str, Any], seg_id: str, fresh: bool = False) -> dict[str, Any]:
    item = {x["id"]: x for x in c["items"]}.get(seg_id)
    if not item or item.get("slot") != "segment":
        raise HTTPException(status_code=404, detail="沒有這個抽段")
    pack = _pack_dir(item)
    g = c["gate"]
    try:
        dm = json.loads((pack / "data/dataset_manifest.json").read_text(encoding="utf-8"))
        z = (pack / dm["pack"]).stat()
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail="實驗包的 dataset_manifest 或 pack 讀不到") from exc
    args = ["--counts", ",".join(map(str, g["counts"])), "--min-sec", str(g["min_sec"]),
            "--dev-min", str(g["dev_min"]), "--train-min", str(g["train_min"])]
    key = (str(pack), z.st_size, z.st_mtime_ns, tuple(args))
    with _gate_lock:
        if not fresh and key in _gate_cache:
            return {**_gate_cache[key], "cached": True}
    script = _gate_script(work_root)
    if not script.is_file():
        raise HTTPException(status_code=503, detail="主機上找不到 speechb_pack_gate.py")
    try:
        proc = subprocess.run([sys.executable, str(script), str(pack), *args], capture_output=True,
                              text=True, timeout=GATE_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"建包檢查超過 {GATE_TIMEOUT_S} 秒") from exc
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["沒有輸出"]
        raise HTTPException(status_code=503, detail="建包檢查失敗：" + tail[0][:200]) from exc
    if proc.returncode not in (0, 1) or bool(result.get("pass")) != (proc.returncode == 0):
        raise HTTPException(status_code=503, detail=f"建包檢查回傳不一致（exit {proc.returncode}）")
    out = {"segment": seg_id, "pack_experiment": item["pack_experiment"], "args": args, "result": result,
           "ran_at": datetime.now(timezone.utc).isoformat(), "pack_sha256": dm.get("sha256")}
    with _gate_lock:
        _gate_cache[key] = out
    return {**out, "cached": False}


# ── 草稿實驗包 ─────────────────────────────────────────────────────────────
def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def build_draft(work_root: Path, c: dict[str, Any], pick: dict[str, str], gate: dict[str, Any] | None,
                user: str | None, derived_from: str | None = None) -> dict[str, Any]:
    by_id = {x["id"]: x for x in c["items"]}
    digest = hashlib.sha256(json.dumps(pick, sort_keys=True).encode()).hexdigest()[:10]
    exp_id = "EXP_ASM_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + digest
    build_first = [k for k, v in pick.items() if v.startswith("new:")]
    seg = by_id.get(pick.get("segment", ""))
    template = _exp_root() / seg["pack_experiment"] if seg and seg.get("pack_experiment") else None
    lineage = None
    if derived_from:  # 從匯入的實驗出發：以它為範本，並記下改了哪幾格
        src_exp, src_ad = read_experiment(derived_from)
        base = import_assembly(c, src_exp, src_ad)["pick"]
        lineage = {"experiment_id": derived_from,
                   "changed": [{"slot": k, "from": base.get(k), "to": pick.get(k)}
                               for k in c["slots"] if base.get(k) != pick.get(k)]}
        if not any(x["slot"] == "segment" for x in lineage["changed"]):
            template = _exp_root() / derived_from

    root = _draft_root(work_root)
    stage = root / ("." + exp_id + ".tmp")
    final = root / exp_id
    stage.mkdir(parents=True)
    try:
        todo = []
        exp: dict[str, Any] = {}
        if template and (template / "experiment.yaml").is_file():
            exp = json.loads((template / "experiment.yaml").read_text(encoding="utf-8"))
            for name in _DATA_COPY:
                src = template / "data" / name
                if src.is_file():
                    (stage / "data").mkdir(exist_ok=True)
                    shutil.copyfile(src, stage / "data" / name)
            ra = template / "runtime-adapter.json"
            if ra.is_file():
                adapter = json.loads(ra.read_text(encoding="utf-8"))
                adapter["experiment"] = exp_id
                variant = (by_id.get(pick.get("projectors", "")) or {}).get("runtime", {}).get("variant")
                a = adapter.get("args", [])
                if variant and "--variant" in a:
                    a[a.index("--variant") + 1] = variant
                elif "--variant" in a:
                    todo.append("Projectors 起點沒有對應的 --variant，要 Study 補")
                adapter.pop("pinned_files", None)
                todo.append("runtime-adapter 的 pinned_files 已拿掉，建包後要重算")
                _atomic_json(stage / "runtime-adapter.json", adapter)
            todo.append(f"data/ 只複製了 manifest；{exp.get('dataset', {}).get('manifest', 'pack')} 指向的資料沿用 {template.name}")
        else:
            todo.append("沒有可沿用的範例包：抽段是新抽的，要先建 data/ 與 runtime-adapter.json")
        for k in build_first:
            todo.append(f"{c['slots'][k]}：要先{c.get('redo', {}).get(k, '重訓')}一份")
        if lineage and not lineage["changed"]:
            todo.append(f"跟 {derived_from} 完全一樣，沒有改任何一格")
        exp.update({
            "experiment_id": exp_id,
            "owner_agent": "Portal-Heron（實驗組裝台草稿）",
            "status": "DRAFT_NOT_LAUNCHABLE",
            "assembler": {"schema": DRAFT_SCHEMA, "components": pick, "build_first": build_first,
                          "components_version": c.get("updated"), "submitted_by": user,
                          "derived_from": lineage,
                          "gate": gate and {"pass": gate["result"]["pass"], "ran_at": gate["ran_at"],
                                            "pack_sha256": gate.get("pack_sha256")},
                          "todo": todo},
        })
        rc = exp.setdefault("research_circuit", {})
        rc["approval_ref"] = "PENDING：Study 確認前不得起跑"
        _atomic_json(stage / "experiment.yaml", exp)  # 與 EP 慣例相同：內容是 JSON
        batch_id = "EXP_ASM_" + datetime.now(timezone.utc).strftime("%Y%m%d")
        intake = {"schema": "bh/exp-assembler-ep-intake/v1", "batch_id": batch_id,
                  "entry": ep_intake_entry(exp, exp_id, lineage),
                  "target_dir": str(_exp_root() / exp_id),
                  "steps": [
                      "Study 確認組件與 approval_ref，把 experiment.yaml 的 status 拿掉、approval_ref 填實際核准",
                      f"把整個資料夾複製到 EP 實驗目錄：{_exp_root() / exp_id}（要在對該目錄有寫權限的節點做）",
                      f"python -m ep.cli.ep experiment validate --path {_exp_root() / exp_id}/experiment.yaml --strict-paths",
                      "照 ep/tools/ready_register.py 把 entry 登記進 EP（會寫 exp_registry.experiments，狀態 NEEDS_RERUN，交 EP 排程）"]}
        _atomic_json(stage / "ep-intake.json", intake)
        _atomic_json(stage / "assembly.json", {"schema": DRAFT_SCHEMA, "experiment_id": exp_id, "components": pick,
                                               "build_first": build_first, "gate": gate, "todo": todo,
                                               "derived_from": lineage,
                                               "template": template.name if template else None})
        os.replace(stage, final)
        try:
            v = ep_validate(work_root, final / "experiment.yaml")
        except OSError as exc:
            v = {"ran": False, "reason": "EP validate 起不來：" + str(exc)[:200]}
        _atomic_json(final / "ep-validate.json", v)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    back = json.loads((final / "assembly.json").read_text(encoding="utf-8"))
    if back.get("experiment_id") != exp_id:
        raise HTTPException(status_code=503, detail="草稿讀回不一致")
    return {"experiment_id": exp_id, "draft_dir": str(final), "build_first": build_first, "todo": todo,
            "derived_from": lineage, "ep_validate": v, "ep_intake": str(final / "ep-intake.json")}



# ── 真實數字：從 EP 實驗目錄讀狀態、進度、預估與實際耗時 ─────────────────────────
def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def experiment_status(exp_id: str) -> dict[str, Any]:
    try:
        return _experiment_status(exp_id)
    except OSError as exc:
        return {"experiment_id": exp_id, "state": "unreadable", "reason": exc.strerror or str(exc)}


def _experiment_status(exp_id: str) -> dict[str, Any]:
    d = _exp_root() / exp_id
    exp = _read_json(d / "experiment.yaml")
    if not isinstance(exp, dict):
        return {"experiment_id": exp_id, "state": "missing"}
    res = exp.get("resources") or {}
    out: dict[str, Any] = {"experiment_id": exp_id,
                           "est_h": round(exp["estimated_runtime_s"] / 3600, 1) if isinstance(exp.get("estimated_runtime_s"), (int, float)) else None,
                           "gpu_mb": res.get("gpu_memory_mb"), "machine": res.get("machine")}
    prog = exp.get("progress") or {}
    final = _read_json(d / "epoch_progress.final.json")
    live = _read_json(d / (prog.get("source") or "epoch_progress.json"))
    results = None
    for a in exp.get("expected_artifacts") or []:
        if isinstance(a, dict) and a.get("kind") == "results" and isinstance(a.get("path"), str) and ".." not in a["path"]:
            rp = d / a["path"]
            if rp.is_file():
                results = rp
    cur_f, tot_f = prog.get("current_field", "step"), prog.get("total_field", "total_steps")
    snap = final if isinstance(final, dict) else live if isinstance(live, dict) else None
    if snap:
        out["progress"] = {"current": snap.get(cur_f), "total": snap.get(tot_f), "unit": prog.get("unit")}
    if results:
        st = results.stat()
        out.update(state="done", finished_at=datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat())
        start = (d / "experiment.yaml").stat().st_mtime
        j = d / "epoch_journal.jsonl"
        if j.is_file():
            try:
                first = j.open(encoding="utf-8").readline()
                ts = json.loads(first).get("ts") or json.loads(first).get("time")
                if isinstance(ts, (int, float)):
                    start = ts
                elif isinstance(ts, str):
                    start = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
            except (OSError, ValueError, json.JSONDecodeError, AttributeError):
                pass
        if st.st_mtime > start:
            out["actual_h"] = round((st.st_mtime - start) / 3600, 1)
    elif isinstance(live, dict):
        p = d / (prog.get("source") or "epoch_progress.json")
        age = time.time() - p.stat().st_mtime
        out.update(state="running" if age <= (prog.get("freshness_sec") or 1800) else "stale",
                   updated_at=datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat())
    else:
        out["state"] = "not_started"
    return out


def component_facts(c: dict[str, Any]) -> dict[str, Any]:
    ids: dict[str, list[str]] = {}
    for it in c["items"]:
        e = it.get("source_experiment") or it.get("pack_experiment")
        if isinstance(e, str) and SAFE_ID.match(e):
            ids.setdefault(e, []).append(it["id"])
    by_exp = {e: experiment_status(e) for e in ids}
    return {"read_at": datetime.now(timezone.utc).isoformat(),
            "items": {i: by_exp[e] for e, items in ids.items() for i in items}}


# ── 匯入：既有實驗 → 四區插槽 ───────────────────────────────────────────────
# 規則寫在組件正本每個 item 的 "match"：[[條件, …], …]，外層任一組成立即符合，內層全部成立。
# 條件 {"path": "exp.dataset.id" | "args.--variant" | "adapter.trainer", 運算子: 值}
# 運算子：eq、ne、re（search，忽略大小寫）、contains（字串或清單）、gt、lt、absent。
# 槽位沒有規則命中時：用相容表推（只剩一個 ok 的組件）→ item 標 "default": true → 留空讓人補。

def _flatten(value: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
    else:
        out[prefix] = value


def experiment_facts(exp: dict[str, Any], adapter: dict[str, Any] | None) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    _flatten(exp, "exp", facts)
    if adapter:
        _flatten({k: v for k, v in adapter.items() if k not in ("args", "pinned_files")}, "adapter", facts)
        args = [str(a) for a in adapter.get("args") or []]
        i = 0
        while i < len(args):
            a = args[i]
            if a.startswith("--"):
                if "=" in a:
                    k, v = a.split("=", 1)
                    facts["args." + k] = v
                elif i + 1 < len(args) and not args[i + 1].startswith("--"):
                    facts["args." + a] = args[i + 1]
                    i += 1
                else:
                    facts["args." + a] = True
            i += 1
    return facts


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _cond(facts: dict[str, Any], cond: dict[str, Any]) -> bool:
    path = cond.get("path", "")
    have = path in facts
    v = facts.get(path)
    for op, want in cond.items():
        if op == "path":
            continue
        if op == "absent":
            if have == bool(want):
                return False
        elif not have:
            return False
        elif op == "eq" and str(v) != str(want):
            return False
        elif op == "ne" and str(v) == str(want):
            return False
        elif op == "re" and not re.search(str(want), str(v), re.I):
            return False
        elif op == "contains" and not (str(want) in v if isinstance(v, list) else str(want).lower() in str(v).lower()):
            return False
        elif op in ("gt", "lt"):
            a, b = _num(v), _num(want)
            if a is None or b is None or (a <= b if op == "gt" else a >= b):
                return False
    return True


def _match(facts: dict[str, Any], item: dict[str, Any]) -> list[dict[str, Any]] | None:
    for alt in item.get("match") or []:
        if alt and all(_cond(facts, c) for c in alt):
            return alt
    return None


def _show(facts: dict[str, Any], alt: list[dict[str, Any]]) -> str:
    parts = []
    for c in alt:
        p = c.get("path", "")
        parts.append(f"{p} 不存在" if "absent" in c else f"{p} = {str(facts.get(p))[:60]}")
    return "；".join(parts)


def import_assembly(c: dict[str, Any], exp: dict[str, Any], adapter: dict[str, Any] | None) -> dict[str, Any]:
    facts = experiment_facts(exp, adapter)
    pick: dict[str, str] = {}
    evidence: dict[str, dict[str, str]] = {}
    for slot in c["slots"]:
        hits = []
        for it in c["items"]:
            if it["slot"] == slot:
                alt = _match(facts, it)
                if alt is not None:
                    hits.append((len(alt), it, alt))
        if hits:
            hits.sort(key=lambda h: -h[0])
            if len(hits) > 1 and hits[0][0] == hits[1][0]:
                evidence[slot] = {"how": "ambiguous", "detail": "多個組件都符合：" + "、".join(h[1]["label"] for h in hits[:4])}
                continue
            _, it, alt = hits[0]
            pick[slot] = it["id"]
            evidence[slot] = {"how": "match", "detail": _show(facts, alt)}
    # 第二輪：沒命中的用相容表推（需要前一輪的結果，例如內容編碼器跟著資料集語言走）
    for _ in range(2):
        asm = Assembly(c, pick)
        for slot in c["slots"]:
            if slot in pick or evidence.get(slot, {}).get("how") == "ambiguous":
                continue
            cands = [it for it in c["items"] if it["slot"] == slot]
            okc = [it for it in cands if asm.check(it)[0] == "ok" and not it.get("match")]
            if len(cands) == 1 or len(okc) == 1:
                it = cands[0] if len(cands) == 1 else okc[0]
                pick[slot] = it["id"]
                evidence[slot] = {"how": "infer", "detail": "這格只有一個相容的組件" if len(cands) > 1 else "這格只有一個組件"}
    for slot in c["slots"]:
        if slot in pick or evidence.get(slot, {}).get("how") == "ambiguous":
            continue
        d = [it for it in c["items"] if it["slot"] == slot and it.get("default")]
        if len(d) == 1:
            pick[slot] = d[0]["id"]
            evidence[slot] = {"how": "default", "detail": "實驗裡沒寫，用預設"}
        else:
            evidence[slot] = {"how": "none", "detail": "實驗裡找不到對應的設定，要手動選"}
    unresolved = [s for s in c["slots"] if s not in pick]
    return {"experiment_id": exp.get("experiment_id"), "pick": pick, "evidence": evidence,
            "unresolved": unresolved, "problems": Assembly(c, pick).problems() if not unresolved else []}


def list_experiments(limit: int = 5000) -> list[dict[str, Any]]:
    root = _exp_root()
    out = []
    try:
        names = [d for d in root.iterdir() if SAFE_ID.match(d.name)]
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"讀不到實驗目錄 {root}") from exc
    # 一個一個包 OSError：node-x 上有些實驗目錄是 700、node-c 經 NFS 讀不到（12-06 讀回 11 個），不能拖垮整批
    found = []
    for d in names:
        y = d / "experiment.yaml"
        try:
            if not d.is_dir() or not y.is_file():  # BEHAVIOR.md 這類檔案不是實驗，不算讀不到
                continue
            e = json.loads(y.read_text(encoding="utf-8"))
            mt = y.stat().st_mtime
        except NotADirectoryError:
            continue
        except OSError:
            out.append({"experiment_id": d.name, "unreadable": True})
            continue
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict):
            found.append((mt, {"experiment_id": d.name, "project": e.get("project"), "status": e.get("status"),
                               "arm": (e.get("research_circuit") or {}).get("arm"),
                               "mtime": datetime.fromtimestamp(mt, timezone.utc).isoformat()}))
    found.sort(key=lambda x: -x[0])
    return [x for _, x in found][:limit] + out


def read_experiment(exp_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if not SAFE_ID.match(exp_id):
        raise HTTPException(status_code=400, detail="實驗名稱格式不對")
    d = _exp_root() / exp_id
    try:
        exp = json.loads((d / "experiment.yaml").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"找不到實驗 {exp_id}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail=f"{exp_id} 的 experiment.yaml 讀不了") from exc
    adapter = None
    ra = d / "runtime-adapter.json"
    if ra.is_file():
        try:
            adapter = json.loads(ra.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            adapter = None
    return exp, adapter


def create_exp_assembler_router(work_root: Path, require_login: Callable, require_admin: Callable,
                                ensure_write_enabled: Callable) -> APIRouter:
    work_root = Path(work_root).resolve()
    router = APIRouter()
    nostore = {"Cache-Control": "no-store"}

    @router.get("/portal/exp-assembler")
    def page(request: Request):
        require_login(request)
        f = _static_root(work_root) / "exp-assembler.html"
        if not f.is_file():
            raise HTTPException(status_code=503, detail="組裝台頁面不在")
        return FileResponse(f, media_type="text/html", headers={"Cache-Control": "no-store, max-age=0"})

    @router.get("/api/exp-assembler/components")
    def components(request: Request):
        require_login(request)
        return JSONResponse(load_components(work_root), headers=nostore)

    @router.get("/api/exp-assembler/gate")
    def gate(segment: str, request: Request):
        require_login(request)
        if not SAFE_ID.match(segment):
            raise HTTPException(status_code=400, detail="segment 格式不對")
        return JSONResponse(bounded(run_gate, work_root, load_components(work_root), segment, timeout=GATE_TIMEOUT_S + 15), headers=nostore)

    @router.get("/api/exp-assembler/facts")
    def facts(request: Request):
        require_login(request)
        return JSONResponse(bounded(component_facts, load_components(work_root), timeout=30), headers=nostore)

    @router.get("/api/exp-assembler/experiments")
    def experiments(request: Request):
        require_login(request)
        return JSONResponse({"root": str(_exp_root()), "experiments": bounded(list_experiments)}, headers=nostore)

    @router.get("/api/exp-assembler/import")
    def do_import(experiment: str, request: Request):
        require_login(request)
        exp, adapter = bounded(read_experiment, experiment)
        return JSONResponse(import_assembly(load_components(work_root), exp, adapter), headers=nostore)

    @router.post("/api/exp-assembler/submit")
    async def submit(request: Request):
        require_admin(request)
        ensure_write_enabled(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="要 JSON") from exc
        pick = body.get("pick") if isinstance(body, dict) else None
        if not isinstance(pick, dict) or not all(isinstance(k, str) and isinstance(v, str) and SAFE_ID.match(v)
                                                 for k, v in pick.items()):
            raise HTTPException(status_code=400, detail="pick 格式不對")
        c = load_components(work_root)
        pick = {k: pick[k] for k in c["slots"] if k in pick}
        bad = Assembly(c, pick).problems()
        if bad:
            raise HTTPException(status_code=409, detail="相容表沒過：" + "；".join(bad))
        g = None
        if not pick["segment"].startswith("new:"):
            g = bounded(run_gate, work_root, c, pick["segment"], True, timeout=GATE_TIMEOUT_S + 15)
            if not g["result"]["pass"]:
                raise HTTPException(status_code=409, detail="建包檢查沒過：" + "；".join(g["result"]["fail"]))
        df = body.get("derived_from")
        if df is not None and not (isinstance(df, str) and SAFE_ID.match(df)):
            raise HTTPException(status_code=400, detail="derived_from 格式不對")
        out = bounded(build_draft, work_root, c, pick, g, getattr(request.state, "username", None), df, timeout=90)
        return JSONResponse({"ok": True, **out, "gate": g}, headers=nostore)

    return router
