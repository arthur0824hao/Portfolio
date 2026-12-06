from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from modules.registry_support import atomic_write_yaml, load_yaml_mapping, utc_now_iso


def component_registry_dir(root: Path) -> Path:
    return root / "registry" / "components"


def registry_path(root: Path) -> Path:
    return component_registry_dir(root) / "registry.yaml"


def state_path(root: Path) -> Path:
    return component_registry_dir(root) / "state.yaml"


def ensure_runtime_files(root: Path) -> None:
    path = state_path(root)
    if not path.exists():
        atomic_write_yaml(
            path,
            {
                "schema_version": 1,
                "bundle": "B-bhcns-component-registry-v1",
                "entries": [],
            },
        )


def _load_registry(root: Path) -> dict[str, Any]:
    return load_yaml_mapping(registry_path(root), default={"schema_version": 1, "components": []})


def _components(root: Path) -> list[dict[str, Any]]:
    loaded = _load_registry(root)
    rows = loaded.get("components")
    components = rows if isinstance(rows, list) else []
    overrides = _load_enabled_overrides(root)
    effective: list[dict[str, Any]] = []
    for row in components:
        if not isinstance(row, dict):
            effective.append(row)
            continue
        next_row = dict(row)
        row_id = str(next_row.get("id") or "")
        if row_id in overrides:
            next_row["enabled"] = overrides[row_id]["enabled"]
            next_row["enabled_source"] = "state-override"
        else:
            next_row["enabled_source"] = "registry"
        effective.append(next_row)
    return effective


def _load_state(root: Path) -> dict[str, Any]:
    ensure_runtime_files(root)
    return load_yaml_mapping(state_path(root), default={"schema_version": 1, "entries": []})


def _load_enabled_overrides(root: Path) -> dict[str, dict[str, Any]]:
    state = _load_state(root)
    rows = state.get("component_overrides")
    if not isinstance(rows, list):
        return {}
    overrides: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_id = str(row.get("id") or "")
        if row_id:
            overrides[row_id] = row
    return overrides


def _resolve_path(value: str, root: Path) -> Path:
    expanded = value.replace("${BH_CNS_ROOT}", str(root))
    expanded = expanded.replace("${WORK_ROOT}", os.environ.get("BH_CNS_WORK_ROOT", "<WORK_ROOT>"))
    path = Path(expanded)
    if path.is_absolute():
        return path
    return root / path


def _entrypoint_path(component: dict[str, Any], root: Path) -> Path | None:
    entrypoint = component.get("primary_entrypoint")
    if not isinstance(entrypoint, dict):
        return None
    path = entrypoint.get("path")
    if not path:
        return None
    return _resolve_path(str(path), root)


def _run_health(component: dict[str, Any], root: Path, timeout: float) -> dict[str, Any]:
    health = component.get("health")
    if not isinstance(health, dict):
        return {"state": "BH_COMPONENT_WATCH", "error": "missing health contract"}
    command = health.get("command")
    if not isinstance(command, list) or not command:
        return {"state": "BH_COMPONENT_WATCH", "error": "missing health command"}
    resolved_command = [str(item).replace("${BH_CNS_ROOT}", str(root)).replace("${WORK_ROOT}", os.environ.get("BH_CNS_WORK_ROOT", "<WORK_ROOT>")) for item in command]
    env = os.environ.copy()
    extra_env = health.get("env")
    if isinstance(extra_env, dict):
        env.update({str(key): str(value) for key, value in extra_env.items()})
    try:
        proc = subprocess.run(
            resolved_command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except Exception as exc:
        return {"state": "BH_COMPONENT_PAIN", "error": str(exc), "command": resolved_command}
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    expected = str(health.get("success_contains") or "").strip()
    ok = proc.returncode == 0 and (not expected or expected in stdout)
    return {
        "state": "BH_COMPONENT_CLEAR" if ok else "BH_COMPONENT_PAIN",
        "returncode": proc.returncode,
        "command": resolved_command,
        "stdout_tail": stdout[-800:],
        "stderr_tail": stderr[-800:],
    }


def list_components(root: Path) -> dict[str, Any]:
    ensure_runtime_files(root)
    components = _components(root)
    return {
        "status": "ok",
        "action": "list",
        "bundle": "B-bhcns-component-registry-v1",
        "registry_file": str(registry_path(root)),
        "state_file": str(state_path(root)),
        "component_count": len(components),
        "components": components,
    }


def verify_components(
    root: Path,
    *,
    component_id: str | None = None,
    run_health: bool = False,
    timeout: float = 5.0,
) -> dict[str, Any]:
    ensure_runtime_files(root)
    rows = _components(root)
    if component_id:
        rows = [row for row in rows if isinstance(row, dict) and row.get("id") == component_id]
    findings: list[dict[str, Any]] = []
    health_results: list[dict[str, Any]] = []
    required_fields = ("id", "owner", "enabled", "class", "primary_entrypoint", "surfaces", "antigens")
    for row in rows:
        if not isinstance(row, dict):
            findings.append({"id": None, "severity": "block", "summary": "component row is not a mapping"})
            continue
        row_id = row.get("id")
        missing = [field for field in required_fields if field not in row]
        if missing:
            findings.append({"id": row_id, "severity": "block", "summary": "missing required fields", "missing": missing})
        entrypoint = _entrypoint_path(row, root)
        if entrypoint is None:
            findings.append({"id": row_id, "severity": "block", "summary": "missing primary entrypoint path"})
        elif not entrypoint.exists():
            findings.append({"id": row_id, "severity": "block", "summary": "primary entrypoint missing", "path": str(entrypoint)})
        surfaces = row.get("surfaces")
        if not isinstance(surfaces, list) or not surfaces:
            findings.append({"id": row_id, "severity": "warn", "summary": "component has no surfaces"})
        if run_health and row.get("enabled", True):
            health_result = _run_health(row, root, timeout)
            health_result["id"] = row_id
            health_results.append(health_result)
            if health_result.get("state") == "BH_COMPONENT_PAIN":
                findings.append(
                    {
                        "id": row_id,
                        "severity": "block",
                        "summary": "component health command failed",
                        "health": health_result,
                    }
                )
    state = "BH_COMPONENT_CLEAR" if not findings else "BH_COMPONENT_PAIN"
    payload = {
        "status": "ok" if not findings else "error",
        "action": "verify",
        "bundle": "B-bhcns-component-registry-v1",
        "state": state,
        "checked_components": len(rows),
        "finding_count": len(findings),
        "findings": findings,
        "health_results": health_results,
        "registry_file": str(registry_path(root)),
        "state_file": str(state_path(root)),
    }
    runtime = _load_state(root)
    runtime["updated_at"] = utc_now_iso()
    runtime["last_verify"] = {
        "state": state,
        "checked_components": len(rows),
        "finding_count": len(findings),
        "run_health": run_health,
    }
    atomic_write_yaml(state_path(root), runtime)
    return payload


def set_component_enabled(root: Path, *, component_id: str, enabled: bool, reason: str) -> dict[str, Any]:
    ensure_runtime_files(root)
    ids = {str(row.get("id")) for row in _components(root) if isinstance(row, dict)}
    if component_id not in ids:
        return {
            "status": "error",
            "action": "enable" if enabled else "disable",
            "state": "BH_COMPONENT_PAIN",
            "component_id": component_id,
            "error": f"unknown component: {component_id}",
        }
    state = _load_state(root)
    rows = state.get("component_overrides")
    overrides = rows if isinstance(rows, list) else []
    next_override = {
        "id": component_id,
        "enabled": enabled,
        "reason": reason,
        "updated_at": utc_now_iso(),
    }
    state["component_overrides"] = [
        row for row in overrides if not (isinstance(row, dict) and row.get("id") == component_id)
    ] + [next_override]
    state["updated_at"] = utc_now_iso()
    atomic_write_yaml(state_path(root), state)
    return {
        "status": "ok",
        "action": "enable" if enabled else "disable",
        "state": "BH_COMPONENT_CLEAR",
        "component_id": component_id,
        "enabled": enabled,
        "state_file": str(state_path(root)),
    }
