from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from modules.registry_support import load_yaml_mapping


def consciousness_registry_dir(root: Path) -> Path:
    return root / "registry" / "consciousness"


def registry_path(root: Path) -> Path:
    return consciousness_registry_dir(root) / "registry.yaml"


def _work_root() -> Path:
    return Path(os.environ.get("BH_CNS_WORK_ROOT", "<WORK_ROOT>")).resolve()


def _expand(value: str, root: Path) -> str:
    return (
        value.replace("${BH_CNS_ROOT}", str(root))
        .replace("${WORK_ROOT}", str(_work_root()))
        .replace("${HOME}", str(Path.home()))
    )


def _load_registry(root: Path) -> dict[str, Any]:
    return load_yaml_mapping(registry_path(root), default={"schema_version": 1, "agents": []})


def _agents(root: Path) -> list[dict[str, Any]]:
    loaded = _load_registry(root)
    rows = loaded.get("agents")
    return rows if isinstance(rows, list) else []


def _agent_row(root: Path, agent: str) -> dict[str, Any] | None:
    wanted = agent.lower()
    for row in _agents(root):
        if isinstance(row, dict) and str(row.get("id") or "").lower() == wanted:
            return row
    return None


def _iter_required_paths(row: dict[str, Any], root: Path) -> list[dict[str, str]]:
    paths: list[dict[str, str]] = []
    for item in row.get("required_context", []) or []:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if path:
            paths.append(
                {
                    "kind": str(item.get("kind") or "context"),
                    "path": _expand(str(path), root),
                    "inject": str(bool(item.get("inject", True))).lower(),
                }
            )
    return paths


def _knowledge_context(root: Path) -> dict[str, Any]:
    common = load_yaml_mapping(
        root / "registry" / "knowledge" / "common_sense.yaml",
        default={"entries": []},
    )
    terminology = load_yaml_mapping(
        root / "registry" / "knowledge" / "terminology.yaml",
        default={"terms": []},
    )
    common_entries = common.get("entries") if isinstance(common.get("entries"), list) else []
    terms = terminology.get("terms") if isinstance(terminology.get("terms"), list) else []
    return {
        "common_sense": [
            {
                "id": row.get("id"),
                "title": row.get("title"),
                "content": row.get("content"),
            }
            for row in common_entries
            if isinstance(row, dict) and row.get("status", "active") == "active"
        ],
        "terms": [
            {
                "key": row.get("key"),
                "term": row.get("term"),
                "definition": row.get("definition"),
                "canonical_usage": row.get("canonical_usage"),
            }
            for row in terms
            if isinstance(row, dict) and row.get("status", "active") == "active"
        ],
    }


def list_consciousnesses(root: Path) -> dict[str, Any]:
    rows = _agents(root)
    return {
        "status": "ok",
        "action": "list",
        "bundle": "B-bhcns-consciousness-bootstrap-v1",
        "registry_file": str(registry_path(root)),
        "agent_count": len(rows),
        "agents": rows,
    }


def bootstrap_context(root: Path, *, agent: str) -> dict[str, Any]:
    row = _agent_row(root, agent)
    if row is None:
        return {
            "status": "error",
            "action": "bootstrap",
            "state": "BH_CONSCIOUSNESS_PAIN",
            "agent": agent,
            "errors": [f"unknown-agent:{agent}"],
            "registry_file": str(registry_path(root)),
        }
    required_paths = _iter_required_paths(row, root)
    missing = [item for item in required_paths if not Path(item["path"]).exists()]
    postcompact = row.get("postcompact", {}) if isinstance(row.get("postcompact"), dict) else {}
    payload = {
        "status": "ok" if not missing else "error",
        "action": "bootstrap",
        "bundle": "B-bhcns-consciousness-bootstrap-v1",
        "state": "BH_CONSCIOUSNESS_CLEAR" if not missing else "BH_CONSCIOUSNESS_PAIN",
        "agent": row.get("id"),
        "runtime": row.get("runtime"),
        "role": row.get("role"),
        "required_context": required_paths,
        "missing_paths": missing,
        "injection_order": row.get("injection_order", []),
        "postcompact": {
            "injects_context": bool(postcompact.get("injects_context", True)),
            "resume_surface": _expand(str(postcompact.get("resume_surface") or "${WORK_ROOT}/.bh/scripts/postcompact-resurface.sh"), root),
            "handoff_dir": _expand(str(postcompact.get("handoff_dir") or "${WORK_ROOT}/.bh/handoff"), root),
        },
        "memory_policy": row.get("memory_policy", {}),
        "knowledge_context": _knowledge_context(root),
        "registry_file": str(registry_path(root)),
    }
    return payload


def verify_consciousnesses(root: Path) -> dict[str, Any]:
    rows = _agents(root)
    payloads = [bootstrap_context(root, agent=str(row.get("id"))) for row in rows if isinstance(row, dict)]
    findings = [
        {
            "agent": payload.get("agent"),
            "missing_paths": payload.get("missing_paths", []),
            "errors": payload.get("errors", []),
        }
        for payload in payloads
        if payload.get("state") != "BH_CONSCIOUSNESS_CLEAR"
    ]
    return {
        "status": "ok" if not findings else "error",
        "action": "verify",
        "bundle": "B-bhcns-consciousness-bootstrap-v1",
        "state": "BH_CONSCIOUSNESS_CLEAR" if not findings else "BH_CONSCIOUSNESS_PAIN",
        "checked_agents": len(payloads),
        "finding_count": len(findings),
        "findings": findings,
        "registry_file": str(registry_path(root)),
    }
