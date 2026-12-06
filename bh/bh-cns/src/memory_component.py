from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from modules.component_registry import _components, _resolve_path


def _work_root() -> Path:
    return Path(os.environ.get("BH_CNS_WORK_ROOT", "<WORK_ROOT>")).resolve()


def _memory_component(root: Path) -> dict[str, Any] | None:
    for row in _components(root):
        if isinstance(row, dict) and row.get("id") == "skill-system-memory":
            return row
    return None


def _memory_entrypoint(root: Path) -> Path:
    component = _memory_component(root)
    if component is None:
        raise RuntimeError("skill-system-memory component is not registered")
    entrypoint = component.get("primary_entrypoint")
    if not isinstance(entrypoint, dict) or not entrypoint.get("path"):
        raise RuntimeError("skill-system-memory component has no primary entrypoint path")
    path = _resolve_path(str(entrypoint["path"]), root)
    if not path.exists():
        raise RuntimeError(f"skill-system-memory entrypoint missing: {path}")
    return path


def memory_command(
    root: Path,
    *,
    action: str,
    argv: list[str],
    stdin: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    mem_py = _memory_entrypoint(root)
    command = ["python3", str(mem_py), action, *argv]
    env = os.environ.copy()
    env.setdefault("SKILL_PGDATABASE", "Work-memory")
    try:
        proc = subprocess.run(
            command,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except Exception as exc:
        return {
            "status": "error",
            "state": "BH_MEMORY_COMPONENT_PAIN",
            "action": action,
            "command": command,
            "error": str(exc),
        }
    state = "BH_MEMORY_COMPONENT_CLEAR" if proc.returncode == 0 else "BH_MEMORY_COMPONENT_PAIN"
    return {
        "status": "ok" if proc.returncode == 0 else "error",
        "state": state,
        "action": action,
        "command": command,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "database": env.get("SKILL_PGDATABASE"),
        "transport": "plugin-direct",
    }


def memory_mcp_config_check(root: Path) -> dict[str, Any]:
    work = _work_root()
    expected_server = work / "Project" / "skills" / "skills" / "skill-system-memory" / "mcp" / "server.py"
    stale_markers = [
        "/datas/node-x/arthur0824hao/.claude/skills/skill-system-memory/mcp/server.py",
        "/datas/node-x/arthur0824hao/.agents/skills/skill-system-memory/mcp/server.py",
    ]
    candidates = [
        work / ".mcp.json",
        Path.home() / ".codex" / "config.toml",
        Path.home() / ".agents" / "skills" / "skill-system-memory" / "mcp.json",
        Path.home() / ".config" / "Code" / "User" / "mcp.json",
    ]
    findings: list[dict[str, Any]] = []
    checked: list[str] = []
    for path in candidates:
        if not path.exists() or not path.is_file():
            continue
        checked.append(str(path))
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append({"path": str(path), "severity": "block", "summary": "unreadable MCP config", "error": str(exc)})
            continue
        if "skill-system-memory" not in text:
            continue
        if str(expected_server) not in text:
            findings.append(
                {
                    "path": str(path),
                    "severity": "warn",
                    "summary": "memory MCP config does not point at canonical Work server path",
                    "expected": str(expected_server),
                }
            )
        for marker in stale_markers:
            if marker in text:
                findings.append(
                    {
                        "path": str(path),
                        "severity": "block",
                        "summary": "memory MCP config references stale server sheath",
                        "stale_marker": marker,
                        "expected": str(expected_server),
                    }
                )
    state = "BH_MEMORY_MCP_CLEAR" if not findings else "BH_MEMORY_MCP_PAIN"
    return {
        "status": "ok" if not findings else "error",
        "state": state,
        "action": "mcp-check",
        "expected_server": str(expected_server),
        "checked_configs": checked,
        "finding_count": len(findings),
        "findings": findings,
        "note": "MCP remains optional edge; plugin-direct memory API is authoritative.",
    }
