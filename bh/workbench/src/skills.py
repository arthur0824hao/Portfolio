"""Skills panel router (P-Lark-100, Arthur Q1=C/Q2=A+C/Q3=A; Lark design / Finch impl).

Thin VIEW over the existing skill truth — does NOT re-create it (Lark spec §1):
  - catalog truth  : .bh/config/skill-registry.yaml  (skills.<name>)
  - role usage      : plugins/.../registry/consciousness/role_bundles.yaml (bundles.<role>.skills)
  - add/remove nerve: .bh/scripts/bh-skill-fetch.sh  (Vercel skills add + BH governance ingest)

Endpoints (server.py include_router; require_login injected):
  GET  /api/skills/list            registry rows + roles[] (joined from role_bundles)
  GET  /api/skills/routes/{name}   which roles use this skill + last_audited
  POST /api/skills/add             thin shell → bh-skill-fetch.sh (2-stage: dry_run preview → apply)
  POST /api/skills/update          in-place edit of one registry entry (owner/risk_tier/status/visibility)
  POST /api/skills/remove          remove a registry entry (2-stage; external .agents removal noted)
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[3])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402


def _roster():
    """Roster SSoT (P-Finch-343): agent names from agent-slots.yaml via the body adapter.
    (The old sys.path join used parents[4]/.bh/scripts/lib = .bh/.bh/scripts/lib, so it always fell
    back to the static list.)"""
    return bh_body.agent_set()


WORK = Path(os.environ["WORK_ROOT"]) if os.environ.get("WORK_ROOT") else Path(__file__).resolve().parents[5]  # host-agnostic (Arthur finch-434 directive; was stale /share/node-x → upload-500 class)
REGISTRY = WORK / ".bh/config/skill-registry.yaml"
ROLE_BUNDLES = WORK / "Project/plugins/bh-cns/skills/skill-system-bh-cns/registry/consciousness/role_bundles.yaml"
FETCH_NERVE = bh_body.nerve_path("skill-fetch")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")          # skill-name guard (no path traversal)
_REPO_RE = re.compile(r"^[A-Za-z0-9_./:-]{3,200}$")        # github repo/url guard


def _load_yaml(path: Path) -> dict:
    import yaml
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _skill_to_roles() -> dict[str, list[str]]:
    """Map skill-name → [roles] from role_bundles.yaml IF it lists skills per role.

    NOTE (Finch 2026-06-05, verified): the current role_bundles.yaml `bundles.<role>` only holds
    {consciousness_class, organs, layers} — there is NO explicit per-role `skills` list. So this scan
    yields nothing today; the caller falls back to the skill's `owner` as the role-usage truth. Kept
    forward-compatible: if a `skills:` list is ever added under a bundle, it is picked up here.
    """
    out: dict[str, list[str]] = {}
    data = _load_yaml(ROLE_BUNDLES)
    bundles = data.get("bundles", {}) if isinstance(data, dict) else {}
    if isinstance(bundles, dict):
        for role, spec in bundles.items():
            sk = (spec or {}).get("skills", []) if isinstance(spec, dict) else (spec or [])
            for s in (sk or []):
                name = s if isinstance(s, str) else (s.get("name") if isinstance(s, dict) else None)
                if name:
                    out.setdefault(name, []).append(role)
    return out


def _roles_for(name: str, owner: str, roles_map: dict[str, list[str]]) -> list[str]:
    """Role-usage = role_bundles skill list (if present) ∪ the skill's owner role (always-available truth)."""
    return sorted(set(roles_map.get(name, []) + ([owner] if owner else [])))


def create_skills_router(require_login) -> APIRouter:
    router = APIRouter()

    async def _body(request: Request) -> dict[str, Any]:
        try:
            return await request.json()
        except Exception:
            return {}

    @router.get("/api/skills/list")
    async def skills_list(request: Request) -> JSONResponse:
        require_login(request)
        reg = _load_yaml(REGISTRY)
        skills = reg.get("skills", {}) if isinstance(reg, dict) else {}
        roles_map = _skill_to_roles()
        # layer 判別 (Finch-296 Q1: discovery-chain / 三層 view). BH.sk-canonical = .agents/skills/<name>
        # 是 symlink 指向 Project/skills/skills/system/skill-system-* (層 A operator + 層 B framework 都在);
        # real dir = 只有層 A operator; 不存在/external = external。
        _agents_skills = WORK / ".agents" / "skills"
        def _layer_of(name: str, source: str) -> str:
            try:
                p = _agents_skills / name
                if p.is_symlink():
                    tgt = os.readlink(p)
                    if "skill-system-" in tgt or "Project/skills" in tgt:
                        return "A+B (BH.sk canonical)"
                    return "A (operator symlink)"
                if p.is_dir():
                    return "A (operator-only)"
            except Exception:
                pass
            return "external" if source == "external" else "A (operator-only)"
        rows = []
        for name, v in (skills.items() if isinstance(skills, dict) else []):
            v = v if isinstance(v, dict) else {}
            rows.append({
                "name": name,
                "source": v.get("source", "internal"),
                "owner": v.get("owner", ""),
                "risk": v.get("risk_tier", v.get("risk", "")),
                "status": v.get("status", ""),
                "category": v.get("category", ""),
                "type": v.get("type", ""),
                "layer": _layer_of(name, v.get("source", "internal")),
                "entrypoint": v.get("entrypoint", v.get("path", "")),
                "description": v.get("description", ""),
                "tags": v.get("tags", []) or [],
                "roles": _roles_for(name, v.get("owner", ""), roles_map),
            })
        rows.sort(key=lambda r: (r["source"] != "internal", r["name"]))
        return JSONResponse({"rows": rows, "count": len(rows)})

    @router.get("/api/skills/routes/{name}")
    async def skills_routes(name: str, request: Request) -> JSONResponse:
        require_login(request)
        if not _NAME_RE.match(name):
            raise HTTPException(status_code=400, detail="invalid skill name")
        reg = _load_yaml(REGISTRY)
        skills = reg.get("skills", {}) if isinstance(reg, dict) else {}
        if name not in skills:
            raise HTTPException(status_code=404, detail=f"unknown skill: {name}")
        v = skills[name] if isinstance(skills[name], dict) else {}
        return JSONResponse({
            "name": name,
            "roles": _roles_for(name, v.get("owner", ""), _skill_to_roles()),
            "last_audited": v.get("last_audited"),
            "owner": v.get("owner", ""),
            "source": v.get("source", "internal"),
        })

    @router.post("/api/skills/add")
    async def skills_add(request: Request) -> JSONResponse:
        # Thin shell over bh-skill-fetch.sh (no re-implementation). 2-stage: dry_run preview → apply.
        require_login(request)
        b = await _body(request)
        repo = str(b.get("repo") or "").strip()
        if not _REPO_RE.match(repo):
            raise HTTPException(status_code=400, detail="invalid or missing repo")
        if not FETCH_NERVE.is_file():
            raise HTTPException(status_code=500, detail="bh-skill-fetch.sh missing")
        cmd = ["bash", str(FETCH_NERVE), repo]
        if b.get("skill"):
            sk = str(b["skill"]).strip()
            if not _NAME_RE.match(sk):
                raise HTTPException(status_code=400, detail="invalid skill name")
            cmd += ["--skill", sk]
        owner = str(b.get("owner") or "").strip().lower()
        if owner:
            if owner not in _roster():  # was hardcoded MISSING corvus
                raise HTTPException(status_code=400, detail="invalid owner")
            cmd += ["--owner", owner]
        risk = str(b.get("risk") or "high").strip().lower()   # external default high (Lark §2 governance)
        if risk not in ("low", "high"):
            risk = "high"
        cmd += ["--risk", risk]
        if b.get("dry_run", True):
            cmd += ["--dry-run"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(WORK))
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="bh-skill-fetch timed out")
        return JSONResponse({
            "dry_run": bool(b.get("dry_run", True)),
            "ok": r.returncode == 0,
            "stdout": r.stdout[-4000:],
            "stderr": r.stderr[-2000:],
            "cmd": " ".join(cmd[2:]),
        }, status_code=(200 if r.returncode == 0 else 400))

    @router.post("/api/skills/update")
    async def skills_update(request: Request) -> JSONResponse:
        # In-place edit of one registry entry's mutable fields. ruamel round-trip preserves comments/order
        # if available; else PyYAML (sort_keys=False). Only whitelisted fields editable.
        require_login(request)
        b = await _body(request)
        name = str(b.get("name") or "").strip()
        if not _NAME_RE.match(name):
            raise HTTPException(status_code=400, detail="invalid skill name")
        fields = {k: b[k] for k in ("owner", "risk_tier", "status", "visibility") if k in b}
        if not fields:
            raise HTTPException(status_code=400, detail="no updatable fields")
        if "owner" in fields and str(fields["owner"]).lower() not in _roster():  # was hardcoded MISSING corvus
            raise HTTPException(status_code=400, detail="invalid owner")
        if "risk_tier" in fields and str(fields["risk_tier"]).lower() not in ("low", "medium", "high"):
            raise HTTPException(status_code=400, detail="invalid risk_tier")
        try:
            from ruamel.yaml import YAML
            yk = YAML()
            yk.preserve_quotes = True
            with open(REGISTRY, encoding="utf-8") as fh:
                doc = yk.load(fh)
            if name not in doc.get("skills", {}):
                raise HTTPException(status_code=404, detail=f"unknown skill: {name}")
            for k, val in fields.items():
                doc["skills"][name][k] = val
            with open(REGISTRY, "w", encoding="utf-8") as fh:
                yk.dump(doc, fh)
            engine = "ruamel"
        except ImportError:
            import yaml
            doc = _load_yaml(REGISTRY)
            if name not in doc.get("skills", {}):
                raise HTTPException(status_code=404, detail=f"unknown skill: {name}")
            for k, val in fields.items():
                doc["skills"][name][k] = val
            REGISTRY.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
            engine = "pyyaml(comments lost)"
        return JSONResponse({"updated": name, "fields": list(fields), "yaml_engine": engine})

    @router.post("/api/skills/remove")
    async def skills_remove(request: Request) -> JSONResponse:
        # Remove a registry entry. 2-stage (dry_run preview → apply). External skill .agents/skills
        # tree removal is NOT auto-done here (high-risk) — reported for the operator to run the skills CLI.
        require_login(request)
        b = await _body(request)
        name = str(b.get("name") or "").strip()
        if not _NAME_RE.match(name):
            raise HTTPException(status_code=400, detail="invalid skill name")
        reg = _load_yaml(REGISTRY)
        skills = reg.get("skills", {}) if isinstance(reg, dict) else {}
        if name not in skills:
            raise HTTPException(status_code=404, detail=f"unknown skill: {name}")
        entry = skills[name] if isinstance(skills[name], dict) else {}
        external = entry.get("source", "internal") not in ("internal",)
        if b.get("dry_run", True):
            return JSONResponse({"dry_run": True, "would_remove": name, "source": entry.get("source"),
                                 "external_tree_note": (f"external skill — also remove {entry.get('path','.agents/skills/'+name)} "
                                                        f"via skills CLI" if external else None)})
        try:
            from ruamel.yaml import YAML
            yk = YAML(); yk.preserve_quotes = True
            with open(REGISTRY, encoding="utf-8") as fh:
                doc = yk.load(fh)
            del doc["skills"][name]
            with open(REGISTRY, "w", encoding="utf-8") as fh:
                yk.dump(doc, fh)
        except ImportError:
            import yaml
            doc = _load_yaml(REGISTRY)
            del doc["skills"][name]
            REGISTRY.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
        return JSONResponse({"removed": name, "external": external,
                             "external_tree_note": (f"registry entry removed; external tree at "
                                                    f"{entry.get('path','.agents/skills/'+name)} must be removed via skills CLI"
                                                    if external else None)})

    return router
