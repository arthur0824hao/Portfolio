#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
from pathlib import Path
from typing import Any

try:
    import yaml
except Exception:
    yaml = None


WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3])).resolve()
# Roster SSoT (P-Finch-343)
import sys as _sys_roster
from pathlib import Path as _P_roster
_sys_roster.path.insert(0, str(_P_roster(__import__("os").environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))) / ".bh/scripts/lib"))
try:
    from bh_agents import agent_names as _agent_names, agent_set as _agent_set
except Exception:  # fallback
    _agent_names = lambda: ["aster", "wren", "finch", "lark", "corvus"]  # fallback
    _agent_set = lambda: set(_agent_names())  # fallback

REGISTRY = WORK_ROOT / ".bh" / "registry" / "agents.yaml"
REQUIRED_AGENTS = _agent_set()  # SSoT; stale Corvus-retired comment removed (revived 06-05) (disabled entry kept for history, skipped in validate below)
REQUIRED_FIELDS = {"id", "tier", "runtime", "role", "route_owner", "canonical_inbox", "persona", "resume_brief", "pane_resolution"}


def resolve(value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return WORK_ROOT / path


def load_registry(path: Path = REGISTRY) -> dict[str, Any]:
    if yaml is None:
        raise RuntimeError("PyYAML unavailable")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def source_retired_seats() -> set[str]:
    """Seats the husk-indefinite-offline overlay retires at THIS source (seats: list). Their canonical
    inbox/persona paths are deliberately absent here (Raven/Prime 2026-09-03 "no residue" order), so
    validating those paths would report the enforcement of an order as a defect."""
    overlay = WORK_ROOT / ".bh/config/husk-indefinite-offline.yaml"
    try:
        data = yaml.safe_load(overlay.read_text(encoding="utf-8")) or {}
    except Exception:
        return set()
    seats = data.get("seats") if isinstance(data, dict) else None
    return {str(x).strip().lower() for x in seats} if isinstance(seats, list) else set()


def validate_registry(registry: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    retired_here = source_retired_seats()
    agents = registry.get("agents")
    if not isinstance(agents, dict):
        agents = {}
        issues.append("agents_not_object")
    missing = sorted(REQUIRED_AGENTS.difference(agents))
    issues.extend(f"missing_agent:{name}" for name in missing)
    for key, row in agents.items():
        if not isinstance(row, dict):
            issues.append(f"agent_not_object:{key}")
            continue
        # Corvus-retired-2026-05-22 / P-Aster-216: disabled agents keep a history-only entry but are
        # NOT validated for live paths/fields (their persona/resume/pane resolvers are retired/gone).
        if row.get("live_status") == "disabled" or row.get("retired"):
            continue
        if str(key).lower() in retired_here:  # source-retired overlay: paths absent by order, not by defect
            continue
        missing_fields = sorted(field for field in REQUIRED_FIELDS if not row.get(field))
        issues.extend(f"agent_missing_field:{key}:{field}" for field in missing_fields)
        for field in ("canonical_inbox", "persona", "resume_brief"):
            rel = str(row.get(field) or "").strip()
            if rel and not resolve(rel).exists():
                issues.append(f"agent_path_missing:{key}:{field}:{rel}")
        pane = row.get("pane_resolution") or {}
        if isinstance(pane, dict) and pane.get("method") == "script":
            command = str(pane.get("command") or "").strip()
            if not command:
                issues.append(f"agent_missing_pane_command:{key}")
            else:
                first = shlex.split(command)[0]
                if not resolve(first).exists():
                    issues.append(f"agent_path_missing:{key}:pane_command:{first}")
        patterns = pane.get("tmux_patterns") if isinstance(pane, dict) else None
        if not patterns:
            issues.append(f"agent_missing_tmux_patterns:{key}")
    return {
        "ok": not issues,
        "issues": issues,
        "registry_path": REGISTRY.relative_to(WORK_ROOT).as_posix(),
        "agent_count": len(agents),
        "agents": sorted(agents),
        "schema_version": registry.get("schema_version"),
    }


def self_test() -> int:
    payload = validate_registry(load_registry())
    if not payload["ok"]:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 1
    print("PASS bh-agent-registry self-test")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true")
    p_path = sub.add_parser("path")
    p_path.add_argument("agent")
    p_path.add_argument("field")
    p_path.add_argument("--json", action="store_true")
    sub.add_parser("self-test")
    args = parser.parse_args()

    if args.command == "self-test":
        return self_test()
    registry = load_registry()
    if args.command == "status":
        payload = validate_registry(registry)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print("BH_AGENT_REGISTRY_OK" if payload["ok"] else "BH_AGENT_REGISTRY_FAIL")
            for issue in payload["issues"]:
                print(issue)
        return 0 if payload["ok"] else 1
    if args.command == "path":
        agents = registry.get("agents") or {}
        row = agents.get(args.agent.lower()) or {}
        value = row.get(args.field)
        if value is None:
            print(f"missing:{args.agent}:{args.field}")
            return 1
        payload = {"agent": args.agent.lower(), "field": args.field, "value": value}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(value)
        return 0
    return 64


if __name__ == "__main__":
    raise SystemExit(main())
