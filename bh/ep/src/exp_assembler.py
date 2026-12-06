"""WB 實驗組裝台（Portal-Heron 2026-12-06）。

- GET  /portal/exp-assembler            頁面（static/exp-assembler.html）
- GET  /api/exp-assembler/components    組件正本（static/exp-assembler-components.json；ModelFoundry 共用）
- GET  /api/exp-assembler/gate?segment= 對該抽段對應的實驗包實跑 speechb_pack_gate.py，回實際段數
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
                user: str | None) -> dict[str, Any]:
    by_id = {x["id"]: x for x in c["items"]}
    digest = hashlib.sha256(json.dumps(pick, sort_keys=True).encode()).hexdigest()[:10]
    exp_id = "EXP_ASM_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + digest
    build_first = [k for k, v in pick.items() if v.startswith("new:")]
    seg = by_id.get(pick.get("segment", ""))
    template = _exp_root() / seg["pack_experiment"] if seg and seg.get("pack_experiment") else None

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
        exp.update({
            "experiment_id": exp_id,
            "owner_agent": "Portal-Heron（實驗組裝台草稿）",
            "status": "DRAFT_NOT_LAUNCHABLE",
            "assembler": {"schema": DRAFT_SCHEMA, "components": pick, "build_first": build_first,
                          "components_version": c.get("updated"), "submitted_by": user,
                          "gate": gate and {"pass": gate["result"]["pass"], "ran_at": gate["ran_at"],
                                            "pack_sha256": gate.get("pack_sha256")},
                          "todo": todo},
        })
        rc = exp.setdefault("research_circuit", {})
        rc["approval_ref"] = "PENDING：Study 確認前不得起跑"
        _atomic_json(stage / "experiment.yaml", exp)  # 與 EP 慣例相同：內容是 JSON
        _atomic_json(stage / "assembly.json", {"schema": DRAFT_SCHEMA, "experiment_id": exp_id, "components": pick,
                                               "build_first": build_first, "gate": gate, "todo": todo,
                                               "template": template.name if template else None})
        os.replace(stage, final)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    back = json.loads((final / "assembly.json").read_text(encoding="utf-8"))
    if back.get("experiment_id") != exp_id:
        raise HTTPException(status_code=503, detail="草稿讀回不一致")
    return {"experiment_id": exp_id, "draft_dir": str(final), "build_first": build_first, "todo": todo}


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
        return JSONResponse(run_gate(work_root, load_components(work_root), segment), headers=nostore)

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
            g = run_gate(work_root, c, pick["segment"], fresh=True)
            if not g["result"]["pass"]:
                raise HTTPException(status_code=409, detail="建包檢查沒過：" + "；".join(g["result"]["fail"]))
        out = build_draft(work_root, c, pick, g, getattr(request.state, "username", None))
        return JSONResponse({"ok": True, **out, "gate": g}, headers=nostore)

    return router
