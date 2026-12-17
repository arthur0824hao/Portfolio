#!/usr/bin/env python3
"""bh.engine hot-plug dispatcher.

Husks install only this entrypoint. Components live in the BH-CNS hook registry
(and optional overlay) and are read on every event — no settings.json rewrite.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML required", file=sys.stderr)
    sys.exit(0)

WORK_ROOT = Path(os.environ.get("WORK_ROOT", "~/Work"))
REGISTRY_SOURCE_CONTRACT = WORK_ROOT / ".bh/engine/registry-source.json"
HUSK_TO_PLATFORM = {"cc": "cc", "claude": "cc", "codex": "codex", "oc": "oc", "opencode": "oc", "pi": "pi"}


class EngineConfigError(RuntimeError):
    """Typed, non-secret configuration failure at the husk entrypoint."""

    def __init__(self, code: str, *, exit_code: int = 0):
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code


def _contract_path(value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise EngineConfigError("registry-source-contract-malformed")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise EngineConfigError("registry-source-contract-malformed")
    return WORK_ROOT / relative


def load_registry_source_contract() -> dict[str, Path]:
    if not REGISTRY_SOURCE_CONTRACT.is_file():
        raise EngineConfigError("registry-source-contract-missing")
    try:
        source = json.loads(REGISTRY_SOURCE_CONTRACT.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EngineConfigError("registry-source-contract-malformed") from exc
    override = source.get("explicit_override") if isinstance(source, dict) else None
    if (
        not isinstance(source, dict)
        or source.get("schema") != "bh.engine.registry-source/v1"
        or source.get("selection") != "EXACT_DECLARED_DEFAULT_ONLY"
        or source.get("implicit_optional_registries") != []
        or not isinstance(override, dict)
        or override.get("argument") != "--registry"
        or override.get("relative_to") != "WORK_ROOT"
        or override.get("fallback_to_default") is not False
        or override.get("uses_default_overlay") is not False
        or override.get("config_failure_exit") != 2
        or source.get("entrypoint_config_failure")
        != "OPEN_WITH_TYPED_DIAGNOSTIC_NO_FALLBACK"
    ):
        raise EngineConfigError("registry-source-contract-malformed")
    return {
        "default_registry": _contract_path(source.get("default_registry")),
        "default_overlay": _contract_path(source.get("default_overlay")),
    }


def load_registry(path: Path, *, source_kind: str) -> dict:
    error_exit = 2 if source_kind == "override" else 0
    if not path.is_file():
        raise EngineConfigError(
            f"{source_kind}-registry-missing", exit_code=error_exit
        )
    try:
        registry = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise EngineConfigError(
            f"{source_kind}-registry-malformed", exit_code=error_exit
        ) from exc
    if (
        not isinstance(registry, dict)
        or not isinstance(registry.get("hooks"), list)
        or not all(isinstance(hook, dict) for hook in registry["hooks"])
    ):
        raise EngineConfigError(
            f"{source_kind}-registry-malformed", exit_code=error_exit
        )
    return registry


def load_default_overlay(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        overlay = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise EngineConfigError("default-overlay-malformed") from exc
    if (
        not isinstance(overlay, dict)
        or not isinstance(overlay.get("hooks", []), list)
        or not all(isinstance(hook, dict) for hook in overlay.get("hooks", []))
    ):
        raise EngineConfigError("default-overlay-malformed")
    return overlay


def components_for(registry: dict, overlay: dict, platform: str, event: str) -> list[dict]:
    out: list[dict] = []
    for h in list(registry.get("hooks") or []) + list(overlay.get("hooks") or []):
        if not h.get("enabled", True):
            continue
        platforms = h.get("applies_to_platforms") or h.get("husks") or []
        if platforms and platform not in platforms:
            continue
        if event not in (h.get("events") or []):
            continue
        out.append(h)
    return out


def matcher_ok(hook: dict, platform: str, tool_name: str) -> bool:
    matcher = hook.get(f"matcher_{platform}") if platform in {"cc", "codex"} else None
    if matcher is None:
        matcher = hook.get("matcher")
    if matcher in (None, "", "*"):
        return True
    if not tool_name:
        return True
    parts = [p.strip() for p in str(matcher).split("|") if p.strip()]
    return tool_name in parts


def script_path(hook: dict) -> Path:
    raw = str(hook.get("script_path") or "")
    raw = raw.replace("~", str(Path.home()))
    p = Path(raw)
    if not p.is_absolute():
        p = WORK_ROOT / raw
    return p


def run_one(hook: dict, event: str, payload: bytes) -> int:
    path = script_path(hook)
    if not path.is_file():
        return 0
    args = (hook.get("event_args") or {}).get(event)
    cmd: list[str]
    if path.suffix == ".py":
        cmd = ["/usr/bin/python3", str(path)]
    elif path.suffix == ".zsh":
        cmd = ["/usr/bin/zsh", "-f", str(path)]
    else:
        cmd = ["/usr/bin/bash", str(path)]
    if args:
        cmd.append(str(args))
    timeout = float(hook.get("timeout") or 8)
    env = os.environ.copy()
    env["BH_ROUTED"] = "1"
    env["BH_ENGINE_COMPONENT"] = str(hook.get("name") or path.name)
    env["WORK_ROOT"] = str(WORK_ROOT)
    try:
        proc = subprocess.run(cmd, input=payload, env=env, timeout=timeout, check=False)
        return int(proc.returncode)
    except Exception:
        return 0 if str(hook.get("fail_mode") or "open") == "open" else 2


def tool_name_from_payload(payload: bytes) -> str:
    if not payload:
        return ""
    try:
        obj = json.loads(payload.decode("utf-8", "replace"))
    except Exception:
        return ""
    if not isinstance(obj, dict):
        return ""
    return str(obj.get("tool_name") or obj.get("toolName") or "")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="bh.engine hot-plug hook dispatcher",
        epilog=(
            "The default registry and overlay come only from "
            ".bh/engine/registry-source.json. --registry replaces both, resolves "
            "relative paths from WORK_ROOT, and exits 2 when invalid."
        ),
    )
    parser.add_argument("--husk", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument(
        "--registry",
        help="explicit registry override; never selected as an implicit fallback",
    )
    parser.add_argument("--list-components", action="store_true")
    args = parser.parse_args()
    platform = HUSK_TO_PLATFORM.get(args.husk, args.husk)
    source = load_registry_source_contract()
    default_registry = source["default_registry"]
    explicit_override = args.registry is not None
    if explicit_override:
        registry_path = Path(args.registry)
        if not registry_path.is_absolute():
            registry_path = WORK_ROOT / registry_path
    else:
        registry_path = default_registry
    source_kind = "override" if explicit_override else "default"
    registry = load_registry(registry_path, source_kind=source_kind)
    overlay = {} if explicit_override else load_default_overlay(source["default_overlay"])
    comps = components_for(registry, overlay, platform, args.event)
    if args.list_components:
        for h in comps:
            print(h.get("name") or script_path(h).name)
        return 0
    payload = sys.stdin.buffer.read()
    tool = tool_name_from_payload(payload)
    deny = False
    for h in comps:
        if not matcher_ok(h, platform, tool):
            continue
        rc = run_one(h, args.event, payload)
        if rc == 2:
            deny = True
    return 2 if deny else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except EngineConfigError as exc:
        print(f"BH_ENGINE_CONFIG_ERROR code={exc.code}", file=sys.stderr)
        raise SystemExit(exc.exit_code)
    except Exception:
        raise SystemExit(0)
