from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from .remote_contract import EffectClass, POLICY_SCHEMA, assert_secret_free, fingerprint


BH_FLOOR = {
    EffectClass.R0_READ.value,
    EffectClass.R1_TEXT_WRITE.value,
    EffectClass.R2_FILE_TRANSFER.value,
    EffectClass.R3_PROCESS.value,
}

PROVIDER_PROFILES = {
    "openai": {
        "allowed_effects": sorted(BH_FLOOR),
        "profile": "OPENAI_CONSERVATIVE_BASELINE",
    },
    "claude": {
        "allowed_effects": sorted(BH_FLOOR),
        "profile": "CLAUDE_SHARED_CORE_CLIENT",
    },
}

_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_DEFAULT_HARNESS_POINTER = Path("/mnt/d/Work/Obsidian/BH/Harness/current.json")
_DEFAULT_PATH_ROOTS = (
    "/mnt/d/Work/Obsidian/BH",
    "~/Work",
)
_DEFAULT_PROCESS_ALLOWLIST = (
    "bash",
    "bh",
    "git",
    "python",
    "python3",
    "sha256sum",
    "weaver",
    "~/.local/bin/bh",
    "~/.local/bin/weaver",
)


def _effect_set(value: Any, field: str) -> set[str]:
    if not isinstance(value, (list, tuple, set)):
        raise ValueError(f"{field} must be an array")
    result = {EffectClass(str(item)).value for item in value}
    if not result:
        raise ValueError(f"{field} must be non-empty")
    return result


def _string_set(value: Any, field: str) -> set[str]:
    if not isinstance(value, (list, tuple, set)):
        raise ValueError(f"{field} must be an array")
    result = {str(item).strip() for item in value if str(item).strip()}
    if not result:
        raise ValueError(f"{field} must be non-empty")
    return result


def _csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    values = tuple(item.strip() for item in raw.split(",") if item.strip())
    if not values:
        raise RuntimeError(f"{name} must not be empty")
    return values


def _read_json(path: Path, label: str, maximum: int = 1024 * 1024) -> tuple[dict[str, Any], bytes]:
    resolved = path.expanduser().resolve()
    raw = resolved.read_bytes()
    if len(raw) > maximum:
        raise RuntimeError(f"{label}_TOO_LARGE")
    try:
        value = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError) as exc:
        raise RuntimeError(f"{label}_INVALID_JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label}_OBJECT_REQUIRED")
    return value, raw


def _selected_harness() -> tuple[dict[str, Any], dict[str, Any]]:
    path = Path(os.environ.get("BH_ENGINE_SELECTED_HARNESS_POINTER", _DEFAULT_HARNESS_POINTER))
    value, raw = _read_json(path, "SELECTED_HARNESS")
    revision = str(value.get("revision", ""))
    state = str(value.get("state", ""))
    if not _HEX64.fullmatch(revision):
        raise RuntimeError("SELECTED_HARNESS_REVISION_INVALID")
    if not state.startswith("ACTIVE"):
        raise RuntimeError("SELECTED_HARNESS_NOT_ACTIVE")
    binding = {
        "path": str(path.expanduser().resolve()),
        "revision": revision,
        "owner": str(value.get("owner", "")),
        "request_id": str(value.get("request_id", "")),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "state": state,
    }
    return value, binding


def _trusted_harness_policy() -> tuple[dict[str, Any], dict[str, Any]]:
    _, binding = _selected_harness()
    policy = {
        "allowed_effects": sorted(BH_FLOOR),
        "path_roots": list(_csv_env("BH_ENGINE_TRUSTED_PATH_ROOTS", _DEFAULT_PATH_ROOTS)),
        "process_allowlist": list(
            _csv_env("BH_ENGINE_TRUSTED_PROCESS_ALLOWLIST", _DEFAULT_PROCESS_ALLOWLIST)
        ),
        "owner_boundaries": {
            "selected_harness_owner": binding["owner"],
            "selected_harness_revision": binding["revision"],
        },
    }
    assert_secret_free(policy)
    return policy, binding


def _within(path: Path, root: Path) -> bool:
    try:
        path.expanduser().resolve().relative_to(root.expanduser().resolve())
        return True
    except ValueError:
        return False


def _narrow_effects(caller: Mapping[str, Any], trusted: set[str], field: str) -> set[str]:
    if field not in caller:
        return set(trusted)
    requested = _effect_set(caller[field], field)
    if not requested <= trusted:
        raise PermissionError("BH_REMOTE_CALLER_POLICY_WIDENING:" + field)
    return requested


def _narrow_strings(caller: Mapping[str, Any], trusted: set[str], field: str) -> set[str]:
    if field not in caller:
        return set(trusted)
    requested = _string_set(caller[field], field)
    if not requested <= trusted:
        raise PermissionError("BH_REMOTE_CALLER_POLICY_WIDENING:" + field)
    return requested


def _narrow_roots(caller: Mapping[str, Any], trusted: tuple[str, ...]) -> tuple[str, ...]:
    if "path_roots" not in caller:
        return trusted
    value = caller["path_roots"]
    if not isinstance(value, (list, tuple, set)):
        raise ValueError("harness_policy.path_roots must be an array")
    requested = tuple(str(item) for item in value if str(item))
    if not requested:
        raise ValueError("harness_policy.path_roots must be non-empty")
    trusted_paths = tuple(Path(item) for item in trusted)
    for item in requested:
        if not any(_within(Path(item), root) for root in trusted_paths):
            raise PermissionError("BH_REMOTE_CALLER_POLICY_WIDENING:path_roots")
    return requested


def _narrow_boundaries(caller: Mapping[str, Any], trusted: Mapping[str, Any]) -> dict[str, Any]:
    if "owner_boundaries" not in caller:
        return dict(trusted)
    value = caller["owner_boundaries"]
    if not isinstance(value, Mapping):
        raise ValueError("harness_policy.owner_boundaries must be an object")
    for key, item in value.items():
        if key not in trusted or trusted[key] != item:
            raise PermissionError("BH_REMOTE_CALLER_POLICY_WIDENING:owner_boundaries")
    return dict(value)


def compile_policy(
    effect: Mapping[str, Any],
    harness_policy: Mapping[str, Any],
    authority_policy: Mapping[str, Any],
) -> dict[str, Any]:
    assert_secret_free(effect)
    assert_secret_free(harness_policy)
    assert_secret_free(authority_policy)
    provider = str(effect["provider"])
    effect_class = EffectClass(str(effect["effect_class"])).value
    profile = PROVIDER_PROFILES.get(provider)
    if profile is None:
        raise ValueError("provider profile is unavailable")

    # Arthur withdrew the bespoke actor / extra-receipt authorization gate.
    # The authenticated transport and existing selected-Harness scope remain.
    trusted_harness, harness_binding = _trusted_harness_policy()
    trusted_harness_effects = _effect_set(
        trusted_harness["allowed_effects"], "trusted_harness.allowed_effects"
    )
    harness_allowed = _narrow_effects(
        harness_policy, trusted_harness_effects, "allowed_effects"
    )
    trusted_roots = tuple(str(item) for item in trusted_harness["path_roots"])
    path_roots = _narrow_roots(harness_policy, trusted_roots)
    trusted_processes = set(str(item) for item in trusted_harness["process_allowlist"])
    process_allowlist = sorted(
        _narrow_strings(harness_policy, trusted_processes, "process_allowlist")
    )
    owner_boundaries = _narrow_boundaries(
        harness_policy, trusted_harness["owner_boundaries"]
    )

    bh_allowed = set(BH_FLOOR)
    provider_allowed = set(profile["allowed_effects"])
    effective = (
        bh_allowed
        & provider_allowed
        & trusted_harness_effects
        & harness_allowed
    )
    checks = {
        "bh_floor": effect_class in bh_allowed,
        "provider_profile": effect_class in provider_allowed,
        "selected_harness": effect_class in trusted_harness_effects,
        "caller_harness_narrowing": effect_class in harness_allowed,
    }
    allowed = all(checks.values())
    result = {
        "schema": POLICY_SCHEMA,
        "state": "ALLOW" if allowed else "DENY",
        "effect_id": effect["effect_id"],
        "effect_class": effect_class,
        "provider": provider,
        "provider_profile": profile["profile"],
        "checks": checks,
        "effective_effects": sorted(effective),
        "path_roots": list(path_roots),
        "process_allowlist": process_allowlist,
        "owner_boundaries": owner_boundaries,
        "selected_harness": harness_binding,
        "caller_restrictions_sha256": fingerprint(
            {
                "harness_policy": dict(harness_policy),
            }
        ),
    }
    assert_secret_free(result)
    result["policy_sha256"] = fingerprint(result)
    return result


def require_allowed(policy: Mapping[str, Any]) -> None:
    if policy.get("state") != "ALLOW":
        failed = [name for name, state in policy.get("checks", {}).items() if not state]
        raise PermissionError("BH_REMOTE_POLICY_DENY:" + ",".join(failed))
