from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any, Iterator, Mapping

from .remote_contract import (
    EffectClass,
    RECEIPT_SCHEMA,
    assert_secret_free,
    fingerprint,
    receipt_identity,
    safe_identity,
    validate_effect,
)
from .remote_policy import compile_policy, require_allowed
from .remote_registry import get_nerve, load_registry

MAX_TEXT_BYTES = 262_144
MAX_OUTPUT_BYTES = 65_536


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_bytes(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".",
        dir=path.parent,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    _atomic_bytes(path, raw)


def _within(path: Path, roots: list[Path]) -> bool:
    candidate = path.expanduser().resolve()
    for root in roots:
        try:
            candidate.relative_to(root.expanduser().resolve())
            return True
        except ValueError:
            continue
    return False


def _clip(raw: bytes) -> str:
    value = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    if len(raw) > MAX_OUTPUT_BYTES:
        value += f"\n<OUTPUT_TRUNCATED original_bytes={len(raw)} limit={MAX_OUTPUT_BYTES}>"
    return value


class RemoteEngine:
    def __init__(self, state_root: Path | None = None, registry_path: Path | None = None) -> None:
        configured = os.environ.get("BH_REMOTE_STATE_ROOT")
        self.state_root = (state_root or Path(configured or "~/.local/state/bh-remote-v0")).expanduser().resolve()
        self.receipts = self.state_root / "receipts"
        self.locks = self.state_root / "locks"
        self.registry = load_registry(registry_path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.locks.mkdir(parents=True, exist_ok=True)
        lock_path = self.locks / "engine.lock"
        handle = lock_path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def _receipt_path(self, effect_id: str) -> Path:
        return self.receipts / f"{safe_identity(effect_id, 'effect_id')}.json"

    def reconcile(self, effect_id: str) -> dict[str, Any]:
        path = self._receipt_path(effect_id)
        if not path.is_file():
            return {"schema": RECEIPT_SCHEMA, "state": "NOT_FOUND", "effect_id": effect_id, "no_replay": True}
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if receipt.get("operation") != "process.start_argv":
            return receipt
        metadata_path = self.state_root / "processes" / f"{safe_identity(effect_id, 'effect_id')}.json"
        if not metadata_path.is_file():
            return receipt
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        current = dict(receipt)
        result = dict(current.get("result", {}))
        for field in ("state", "returncode", "finished_at_epoch"):
            if field in metadata:
                result[field] = metadata[field]
        current["result"] = result
        if metadata.get("state") in {"FINISHED", "TERMINATED"}:
            current["state"] = "PASS" if metadata.get("returncode") == 0 else "RUNTIME_ERROR"
        return current

    def _prepare(
        self,
        effect: Mapping[str, Any],
        operation: str,
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], Path]:
        nerve = get_nerve(self.registry, str(effect.get("nerve_id", "")))
        normalized = validate_effect(effect, nerve["effect_class"])
        assert_secret_free(payload)
        policy = compile_policy(normalized, harness_policy, authority_policy)
        require_allowed(policy)
        identity = receipt_identity(normalized, operation, payload)
        receipt_path = self._receipt_path(normalized["effect_id"])
        return normalized, policy, identity, receipt_path

    def _existing_or_collision(self, path: Path, identity: Mapping[str, Any]) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("identity_sha256") != fingerprint(identity):
            raise RuntimeError("BH_REMOTE_EFFECT_COLLISION")
        reused = dict(existing)
        reused["state"] = "PASS_REUSED"
        reused["effect_started"] = False
        return reused

    def _store(self, path: Path, receipt: dict[str, Any]) -> dict[str, Any]:
        assert_secret_free(receipt)
        _atomic_json(path, receipt)
        readback = json.loads(path.read_text(encoding="utf-8"))
        if readback != receipt:
            raise RuntimeError("BH_REMOTE_RECEIPT_READBACK_MISMATCH")
        return readback

    def _receipt(
        self,
        effect: Mapping[str, Any],
        policy: Mapping[str, Any],
        identity: Mapping[str, Any],
        operation: str,
        result: Mapping[str, Any],
        *,
        mutation: bool,
    ) -> dict[str, Any]:
        return {
            "schema": RECEIPT_SCHEMA,
            "state": "PASS",
            "request_id": effect["request_id"],
            "effect_id": effect["effect_id"],
            "nerve_id": effect["nerve_id"],
            "effect_class": effect["effect_class"],
            "operation": operation,
            "identity_sha256": fingerprint(identity),
            "policy_sha256": policy["policy_sha256"],
            "result": dict(result),
            "mutation": mutation,
            "mutation_receipt": mutation,
            "effect_started": True,
            "unknown_effect": False,
            "no_replay": True,
            "completed_at_epoch": time.time(),
        }

    def file_read(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "file.read", payload, harness_policy, authority_policy)
        roots = [Path(item) for item in policy.get("path_roots", [])]
        target = Path(str(payload["path"])).expanduser().resolve()
        if roots and not _within(target, roots):
            raise PermissionError("BH_REMOTE_PATH_OUTSIDE_ROOTS")
        limit = min(int(payload.get("max_bytes", MAX_TEXT_BYTES)), MAX_TEXT_BYTES)
        raw = target.read_bytes()
        result = {"path": str(target), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "text": _clip(raw[:limit])}
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            return reused or self._store(path, self._receipt(normalized, policy, identity, "file.read", result, mutation=False))

    def file_hash(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "file.hash", payload, harness_policy, authority_policy)
        roots = [Path(item) for item in policy.get("path_roots", [])]
        target = Path(str(payload["path"])).expanduser().resolve()
        if roots and not _within(target, roots):
            raise PermissionError("BH_REMOTE_PATH_OUTSIDE_ROOTS")
        result = {"path": str(target), "bytes": target.stat().st_size, "sha256": _sha256_file(target)}
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            return reused or self._store(path, self._receipt(normalized, policy, identity, "file.hash", result, mutation=False))

    def file_write_text(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "file.write_text", payload, harness_policy, authority_policy)
        roots = [Path(item) for item in policy.get("path_roots", [])]
        target = Path(str(payload["path"])).expanduser().resolve()
        if roots and not _within(target, roots):
            raise PermissionError("BH_REMOTE_PATH_OUTSIDE_ROOTS")
        text = str(payload["text"])
        assert_secret_free(text)
        raw = text.encode("utf-8")
        if len(raw) > MAX_TEXT_BYTES:
            raise ValueError("BH_REMOTE_TEXT_LIMIT")
        before = _sha256_file(target) if target.is_file() else None
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            if reused is not None:
                return reused
            expected = payload.get("expected_sha256")
            if expected is not None and before != expected:
                raise RuntimeError("BH_REMOTE_PREIMAGE_MISMATCH")
            _atomic_bytes(target, raw)
            after = _sha256_file(target)
            result = {"path": str(target), "bytes": len(raw), "before_sha256": before, "after_sha256": after}
            return self._store(path, self._receipt(normalized, policy, identity, "file.write_text", result, mutation=True))

    def file_transfer(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "file.transfer", payload, harness_policy, authority_policy)
        roots = [Path(item) for item in policy.get("path_roots", [])]
        source = Path(str(payload["source"])).expanduser().resolve()
        destination = Path(str(payload["destination"])).expanduser().resolve()
        if roots and (not _within(source, roots) or not _within(destination, roots)):
            raise PermissionError("BH_REMOTE_PATH_OUTSIDE_ROOTS")
        source_sha = _sha256_file(source)
        expected = str(payload.get("expected_sha256", source_sha))
        if source_sha != expected:
            raise RuntimeError("BH_REMOTE_SOURCE_SHA_MISMATCH")
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            if reused is not None:
                return reused
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_name("." + destination.name + ".transfer")
            shutil.copyfile(source, partial)
            if _sha256_file(partial) != source_sha:
                raise RuntimeError("BH_REMOTE_TRANSFER_PARTIAL_MISMATCH")
            os.replace(partial, destination)
            result = {"source": str(source), "destination": str(destination), "bytes": destination.stat().st_size, "sha256": _sha256_file(destination)}
            return self._store(path, self._receipt(normalized, policy, identity, "file.transfer", result, mutation=True))

    def process_start(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "process.start", payload, harness_policy, authority_policy)
        executable = str(payload["executable"])
        allowed = {str(item) for item in policy.get("process_allowlist", [])}
        if executable not in allowed:
            raise PermissionError("BH_REMOTE_PROCESS_OUTSIDE_ALLOWLIST")
        argv = [executable, *[str(item) for item in payload.get("argv", [])]]
        cwd = Path(str(payload.get("cwd", "."))).expanduser().resolve()
        roots = [Path(item) for item in policy.get("path_roots", [])]
        if roots and not _within(cwd, roots):
            raise PermissionError("BH_REMOTE_CWD_OUTSIDE_ROOTS")
        timeout = min(max(int(payload.get("timeout_seconds", 60)), 1), 300)
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            if reused is not None:
                return reused
            completed = subprocess.run(
                argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                start_new_session=True,
                env=os.environ.copy(),
            )
            result = {
                "argv_sha256": fingerprint(argv),
                "cwd": str(cwd),
                "returncode": completed.returncode,
                "stdout": _clip(completed.stdout or b""),
                "stderr": _clip(completed.stderr or b""),
                "timed_out": False,
            }
            receipt = self._receipt(normalized, policy, identity, "process.start", result, mutation=True)
            receipt["state"] = "PASS" if completed.returncode == 0 else "RUNTIME_ERROR"
            return self._store(path, receipt)

    def process_output(
        self,
        effect: Mapping[str, Any],
        payload: Mapping[str, Any],
        harness_policy: Mapping[str, Any],
        authority_policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized, policy, identity, path = self._prepare(effect, "process.output", payload, harness_policy, authority_policy)
        source_effect = safe_identity(str(payload["source_effect_id"]), "source_effect_id")
        source = self.reconcile(source_effect)
        if source.get("state") == "NOT_FOUND":
            raise RuntimeError("BH_REMOTE_SOURCE_EFFECT_NOT_FOUND")
        result = {"source_effect_id": source_effect, "source_receipt_sha256": fingerprint(source), "source_state": source.get("state"), "output": source.get("result", {})}
        with self._locked():
            reused = self._existing_or_collision(path, identity)
            return reused or self._store(path, self._receipt(normalized, policy, identity, "process.output", result, mutation=False))


__all__ = ["RemoteEngine"]
