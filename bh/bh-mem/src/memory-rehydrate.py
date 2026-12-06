#!/usr/bin/env python3
"""Read-only typed-pointer source rehydration for Work-memory."""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from source_pointer import ALLOWED_ROOTS, SHA256_RE, canonical_pointer_digest, parse_utc, validate_pointer

WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))).resolve()
MEM_PY = WORK_ROOT / "Project/BH-skills/skills/system/skill-system-memory/scripts/mem.py"
ALLOWED_ROOT_PATHS = {"Work": WORK_ROOT, "Project": WORK_ROOT / "Project", "Study": WORK_ROOT / "Study"}


def emit(payload: dict[str, Any], code: int) -> int:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return code


def failure(reason: str, detail: str, memory_id: int | None = None) -> tuple[dict[str, Any], int]:
    payload: dict[str, Any] = {"ok": False, "status": "not_rehydratable", "reason": reason, "detail": detail}
    if memory_id is not None:
        payload["memory_id"] = memory_id
    return payload, 1


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return parse_utc(value)


def pointer_from_metadata(metadata: Any) -> dict[str, Any] | None:
    if not isinstance(metadata, dict):
        return None
    direct = metadata.get("source_pointer")
    if isinstance(direct, dict):
        return direct
    provenance = metadata.get("provenance")
    if isinstance(provenance, dict) and isinstance(provenance.get("source_pointer"), dict):
        return provenance["source_pointer"]
    return None


def validate_access(pointer: dict[str, Any], metadata: dict[str, Any], caller: str) -> tuple[bool, str]:
    visibility = pointer.get("visibility")
    if visibility != "private":
        return True, ""
    owners = {str(value) for value in (metadata.get("agent_id"), metadata.get("owner"), metadata.get("created_by"), pointer.get("owner")) if value}
    if caller in owners:
        return True, ""
    return False, f"private source is not owned by caller={caller}"


def resolve_source(pointer: dict[str, Any]) -> tuple[Path | None, str | None]:
    locator = pointer.get("locator")
    kind = pointer.get("kind")
    if kind == "chat" or locator is None:
        return None, "chat or null locator is unsupported"
    if not isinstance(locator, dict):
        return None, "locator must be an object"
    root_name, relative = locator.get("root"), locator.get("path")
    if root_name not in ALLOWED_ROOT_PATHS or not isinstance(relative, str) or not relative.strip():
        return None, "locator root/path is invalid"
    root = ALLOWED_ROOT_PATHS[root_name].resolve()
    target = (root / relative).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None, "locator escapes approved root"
    return target, None


def select_bytes(raw: bytes, selector: Any) -> tuple[bytes | None, str | None]:
    if selector is None:
        return (None, "selector is required for sources larger than 1 MiB") if len(raw) > 1024 * 1024 else (raw, None)
    if not isinstance(selector, dict):
        return None, "selector must be an object"
    has_line = any(key in selector for key in ("line_start", "line_end"))
    has_byte = any(key in selector for key in ("byte_start", "byte_end"))
    if has_line and has_byte:
        return None, "line and byte selectors cannot be combined"
    if has_line:
        try:
            start, end = int(selector.get("line_start", 1)), int(selector.get("line_end", selector.get("line_start", 1)))
        except (TypeError, ValueError):
            return None, "line selector is not an integer"
        if start < 1 or end < start:
            return None, "line selector range is invalid"
        lines = raw.splitlines(keepends=True)
        return (None, "line selector is outside source") if end > len(lines) else (b"".join(lines[start - 1 : end]), None)
    if has_byte:
        try:
            start, end = int(selector.get("byte_start", 0)), int(selector.get("byte_end", len(raw)))
        except (TypeError, ValueError):
            return None, "byte selector is not an integer"
        if start < 0 or end < start or end > len(raw):
            return None, "byte selector range is invalid"
        return raw[start:end], None
    return None, "selector has no supported range"


def rehydrate_pointer(
    pointer: dict[str, Any],
    metadata: dict[str, Any],
    caller: str,
    memory_id: int | None = None,
    memory_loader: Any = None,
    depth: int = 0,
) -> tuple[dict[str, Any], int]:
    validation = validate_pointer(pointer)
    if not validation["ok"]:
        return failure(validation["reason"], validation["detail"], memory_id)
    if pointer.get("redacted") is True:
        return failure("redacted", "source pointer is redacted", memory_id)
    if pointer.get("retention_class") == "unsupported":
        return failure("unsupported_locator", "retention class is unsupported", memory_id)
    expires_at = parse_time(pointer.get("expires_at"))
    if pointer.get("expires_at") is not None and expires_at is None:
        return failure("invalid_pointer", "expires_at is invalid", memory_id)
    if expires_at is not None and datetime.now(timezone.utc) >= expires_at:
        return failure("retention_expired", "source retention has expired", memory_id)
    access_ok, access_detail = validate_access(pointer, metadata, caller)
    if not access_ok:
        return failure("access_denied", access_detail, memory_id)
    if pointer["kind"] == "memory":
        if memory_loader is None or depth >= 4:
            return failure("source_missing", "memory source loader unavailable or pointer chain too deep", memory_id)
        target, target_error = memory_loader(pointer["locator"]["memory_id"])
        if target_error is not None or target is None:
            return failure("source_missing", "memory locator target is unavailable", memory_id)
        target_pointer = pointer_from_metadata(target["metadata"])
        if target_pointer is None:
            return failure("invalid_pointer", "memory locator target has no source_pointer", memory_id)
        payload, code = rehydrate_pointer(
            target_pointer,
            target["metadata"],
            caller,
            target["id"],
            memory_loader=memory_loader,
            depth=depth + 1,
        )
        if code == 0:
            payload["memory_pointer_id"] = memory_id
        return payload, code

    digest = pointer["sha256"]
    target, locator_error = resolve_source(pointer)
    if locator_error is not None or target is None:
        reason = "unsupported_locator" if pointer.get("kind") == "chat" else "access_denied" if "escapes" in (locator_error or "") else "invalid_pointer"
        return failure(reason, locator_error or "source locator is invalid", memory_id)
    if not target.exists():
        return failure("source_missing", str(target), memory_id)
    if not target.is_file():
        return failure("unsupported_locator", "source locator is not a regular file", memory_id)
    try:
        raw = target.read_bytes()
    except PermissionError as exc:
        return failure("access_denied", str(exc), memory_id)
    actual = hashlib.sha256(raw).hexdigest()
    if actual.lower() != digest.lower():
        return failure("checksum_mismatch", f"expected={digest.lower()} actual={actual}", memory_id)
    selected, selector_error = select_bytes(raw, pointer.get("selector"))
    if selector_error is not None or selected is None:
        return failure("selector_invalid", selector_error or "selector returned no bytes", memory_id)
    encoding = pointer.get("encoding", "utf-8")
    if encoding == "base64":
        content = base64.b64encode(selected).decode("ascii")
    elif encoding == "utf-8":
        try:
            content = selected.decode("utf-8")
        except UnicodeDecodeError as exc:
            return failure("selector_invalid", f"selected bytes are not UTF-8: {exc}", memory_id)
    else:
        return failure("unsupported_locator", f"encoding={encoding} is unsupported", memory_id)
    return {"ok": True, "status": "rehydrated", "memory_id": memory_id, "kind": pointer["kind"], "locator": pointer["locator"], "selector": pointer.get("selector"), "sha256_verified": True, "content": content}, 0


def load_memory(memory_id: int) -> tuple[dict[str, Any] | None, tuple[dict[str, Any], int] | None]:
    if not MEM_PY.is_file():
        return None, failure("source_missing", f"canonical mem.py missing: {MEM_PY}")
    spec = importlib.util.spec_from_file_location("bh_memory_mem", MEM_PY)
    if spec is None or spec.loader is None:
        return None, failure("source_missing", "cannot load canonical mem.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn, source, error = module._safe_connect(all_scopes=True)
    if conn is None:
        return None, failure("source_missing", f"Work-memory backend unavailable: {source}: {error}")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, title, content, metadata, deleted_at FROM agent_memories WHERE id = %s", (memory_id,))
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None or row[4] is not None:
        return None, failure("source_missing", f"memory id={memory_id} is unavailable", memory_id)
    metadata = row[3] if isinstance(row[3], dict) else {}
    return {"id": row[0], "title": row[1], "content": row[2], "metadata": metadata}, None


def run_self_test() -> int:
    test_dir = WORK_ROOT / ".bh/artifacts/.memory-rehydrate-self-test"
    test_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=test_dir) as tmp:
        path = Path(tmp) / "source.txt"
        raw = "alpha\nbeta\n".encode("utf-8")
        path.write_bytes(raw)
        base = {"version": "bh-source-pointer/v1", "kind": "artifact", "locator": {"root": "Work", "path": str(path.relative_to(WORK_ROOT))}, "sha256": hashlib.sha256(raw).hexdigest(), "visibility": "shared", "retention_class": "live", "observed_at": "2026-07-12T00:00:00Z", "selector": {"line_start": 2, "line_end": 2}}
        checks: list[bool] = []
        result, code = rehydrate_pointer(base, {}, "raven")
        checks.append(code == 0 and result.get("content") == "beta\n")
        result, code = rehydrate_pointer(dict(base, sha256="0" * 64), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "checksum_mismatch")
        result, code = rehydrate_pointer(dict(base, locator={"root": "Work", "path": ".bh/artifacts/../../../../outside"}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "access_denied")
        result, code = rehydrate_pointer(dict(base, kind="chat", locator=None), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "unsupported_locator")
        missing = dict(base)
        missing.pop("sha256")
        result, code = rehydrate_pointer(missing, {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, kind="arbitrary-secret-kind"), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, version="bh-source-pointer/v999"), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, observed_at="not-a-time"), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, kind="memory", locator={"root": "Work", "path": "memory.txt"}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        memory_pointer = {"version": "bh-source-pointer/v1", "kind": "memory", "locator": {"memory_id": 42}, "sha256": "0" * 64, "visibility": "shared", "retention_class": "Work-memory lifecycle", "observed_at": "2026-07-12T00:00:00Z"}
        memory_pointer["sha256"] = canonical_pointer_digest(memory_pointer)
        target = {"id": 42, "metadata": {"source_pointer": base}}
        result, code = rehydrate_pointer(memory_pointer, {}, "raven", 99, memory_loader=lambda _memory_id: (target, None))
        checks.append(code == 0 and result.get("content") == "beta\n" and result.get("memory_pointer_id") == 99)
        result, code = rehydrate_pointer(dict(base, provenance={"raw_transcript": "NESTED_MUST_NOT_PROJECT"}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, provenance={"memory_id": "not-an-integer"}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, selector={"line_start": "1", "line_end": 1}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "invalid_pointer")
        result, code = rehydrate_pointer(dict(base, selector={"byte_start": 0, "byte_end": 17 * 1024 * 1024}), {}, "raven")
        checks.append(code == 1 and result.get("reason") == "selector_invalid")
        symlink = Path(tmp) / "cross-kind-symlink"
        sentinel_log = WORK_ROOT / ".bh/sentinel-log"
        if sentinel_log.exists():
            symlink.symlink_to(sentinel_log)
            result, code = rehydrate_pointer(dict(base, locator={"root": "Work", "path": str(symlink.relative_to(WORK_ROOT))}), {}, "raven")
            checks.append(code == 1 and result.get("reason") == "access_denied")
    if all(checks):
        print(f"MEMORY-REHYDRATE SELF-TEST PASS ({len(checks)}/{len(checks)})")
        return 0
    print(f"MEMORY-REHYDRATE SELF-TEST FAIL ({sum(checks)}/{len(checks)})", file=sys.stderr)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only typed-pointer Work-memory rehydration")
    parser.add_argument("memory_id", nargs="?", type=int)
    parser.add_argument("--agent", default=os.environ.get("BH_AGENT", os.environ.get("INBOX_FROM", "raven")))
    parser.add_argument("--json", action="store_true", help="emit structured JSON (default)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return run_self_test()
    if args.memory_id is None:
        return emit({"ok": False, "status": "usage_error", "detail": "memory_id is required"}, 2)
    record, error = load_memory(args.memory_id)
    if error is not None:
        payload, code = error
        return emit(payload, code)
    assert record is not None
    pointer = pointer_from_metadata(record["metadata"])
    if pointer is None:
        payload, code = failure("invalid_pointer", "memory metadata has no source_pointer", args.memory_id)
        return emit(payload, code)
    payload, code = rehydrate_pointer(pointer, record["metadata"], args.agent, args.memory_id, memory_loader=load_memory)
    if code == 0:
        payload["title"] = record["title"]
    return emit(payload, code)


if __name__ == "__main__":
    sys.exit(main())
