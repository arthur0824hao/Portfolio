from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from typing import Any, Mapping


class EffectClass(StrEnum):
    R0_READ = "R0_READ"
    R1_TEXT_WRITE = "R1_TEXT_WRITE"
    R2_FILE_TRANSFER = "R2_FILE_TRANSFER"
    R3_PROCESS = "R3_PROCESS"
    R4_DESTRUCTIVE = "R4_DESTRUCTIVE"
    R5_ADMIN = "R5_ADMIN"


EFFECT_CLASSES = tuple(item.value for item in EffectClass)
REMOTE_SCHEMA = "bh/remote-effect/v0"
RECEIPT_SCHEMA = "bh/remote-effect-receipt/v0"
POLICY_SCHEMA = "bh/remote-policy/v0"
REGISTRY_SCHEMA = "bh/remote-nerve-registry/v0"

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{5,191}$")
_SECRET_KEY = re.compile(
    r"(?:token|secret|password|cookie|authorization|api[_-]?key|private[_-]?key|credential)",
    re.IGNORECASE,
)
_TOKEN_LITERAL = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})\b",
    re.IGNORECASE,
)


def canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def safe_identity(value: str, field: str) -> str:
    text = str(value).strip()
    if not _SAFE_ID.fullmatch(text):
        raise ValueError(f"{field} must be a stable BH identity")
    return text


def assert_secret_free(value: Any, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = str(key)
            if _SECRET_KEY.search(name):
                raise ValueError(f"secret-bearing key is outside the credential boundary: {path}.{name}")
            assert_secret_free(item, f"{path}.{name}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_secret_free(item, f"{path}[{index}]")
        return
    if isinstance(value, str) and _TOKEN_LITERAL.search(value):
        raise ValueError(f"secret-like literal is outside the credential boundary: {path}")


def validate_effect(value: Any, expected_class: EffectClass | str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("effect envelope must be an object")
    required = {
        "schema", "request_id", "effect_id", "nerve_id", "provider",
        "effect_class", "no_replay",
    }
    if not required <= set(value) or not set(value) <= required | {"authority"}:
        raise ValueError("effect envelope shape is invalid")
    if value["schema"] != REMOTE_SCHEMA:
        raise ValueError("effect schema is invalid")
    effect_class = EffectClass(str(value["effect_class"]))
    if effect_class != EffectClass(str(expected_class)):
        raise ValueError("effect class does not match the invoked nerve")
    provider = str(value["provider"]).strip().lower()
    if provider not in {"openai", "claude"}:
        raise ValueError("provider must be openai or claude")
    if value["no_replay"] is not True:
        raise ValueError("no_replay must be true")
    normalized = {
        "schema": REMOTE_SCHEMA,
        "request_id": safe_identity(str(value["request_id"]), "request_id"),
        "effect_id": safe_identity(str(value["effect_id"]), "effect_id"),
        "nerve_id": safe_identity(str(value["nerve_id"]), "nerve_id"),
        "provider": provider,
        "effect_class": effect_class.value,
        "no_replay": True,
    }
    if "authority" in value:
        # Previous clients may send this legacy field; it carries no permission.
        assert_secret_free(value["authority"])
    assert_secret_free(normalized)
    return normalized


def receipt_identity(effect: Mapping[str, Any], operation: str, payload: Any) -> dict[str, Any]:
    safe_operation = safe_identity(operation, "operation")
    assert_secret_free(payload)
    return {
        "effect": dict(effect),
        "operation": safe_operation,
        "payload_sha256": fingerprint(payload),
    }
