from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Any

_MAX_TIMEOUT_SECONDS = 300
_MAX_OUTPUT_BYTES = 65536
_SECRET_NAME_RE = re.compile(
    r"(?:TOKEN|SECRET|PASSWORD|COOKIE|AUTHORIZATION|API[_-]?KEY|PRIVATE[_-]?KEY|CREDENTIAL)",
    re.IGNORECASE,
)
_HOST_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:@[A-Za-z0-9_.-]+)?$")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:OPENSSH |RSA |EC |DSA |ED25519 )?PRIVATE KEY-----.*?"
    r"-----END (?:OPENSSH |RSA |EC |DSA |ED25519 )?PRIVATE KEY-----",
    re.DOTALL,
)
_TOKEN_LITERAL_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})\b",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[^\s]+")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?im)^([^\r\n=]*(?:TOKEN|SECRET|PASSWORD|COOKIE|AUTHORIZATION|API[_-]?KEY|PRIVATE[_-]?KEY|CREDENTIAL)[^\r\n=]*=).*?$"
)


def _direct_exec_enabled() -> bool:
    return os.environ.get("BH_ENGINE_DIRECT_EXEC_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _require_enabled() -> None:
    if not _direct_exec_enabled():
        raise RuntimeError("BH_ENGINE_DIRECT_EXEC_DISABLED")


def _normalize_timeout(timeout_seconds: int) -> int:
    value = int(timeout_seconds)
    if value < 1 or value > _MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout_seconds must be between 1 and {_MAX_TIMEOUT_SECONDS}")
    return value


def _resolve_cwd(cwd: str | None) -> Path:
    configured = cwd or os.environ.get("WORK_ROOT") or "."
    path = Path(configured).expanduser().resolve()
    if not path.is_dir():
        raise ValueError("cwd must resolve to an existing directory")
    return path


def _known_secret_values() -> list[str]:
    values = {
        value
        for name, value in os.environ.items()
        if value and len(value) >= 4 and _SECRET_NAME_RE.search(name)
    }
    return sorted(values, key=len, reverse=True)


def redact_output(text: str) -> str:
    value = text
    for secret in _known_secret_values():
        value = value.replace(secret, "<REDACTED>")
    value = _PRIVATE_KEY_RE.sub("<REDACTED_PRIVATE_KEY>", value)
    value = _TOKEN_LITERAL_RE.sub("<REDACTED_TOKEN>", value)
    value = _BEARER_RE.sub(r"\1<REDACTED>", value)
    value = _SECRET_ASSIGNMENT_RE.sub(r"\1<REDACTED>", value)
    return value


def _clip_output(raw: bytes) -> str:
    clipped = raw[:_MAX_OUTPUT_BYTES]
    text = clipped.decode("utf-8", errors="replace")
    if len(raw) > _MAX_OUTPUT_BYTES:
        text += f"\n<OUTPUT_TRUNCATED original_bytes={len(raw)} limit={_MAX_OUTPUT_BYTES}>"
    return redact_output(text)


def _run(argv: list[str], *, cwd: Path, timeout_seconds: int, kind: str, source: str) -> dict[str, Any]:
    timeout = _normalize_timeout(timeout_seconds)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=os.environ.copy(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        stdout, stderr = proc.communicate()

    return {
        "schema": "bh-engine-direct-exec/v1",
        "ok": (not timed_out) and proc.returncode == 0,
        "kind": kind,
        "cwd": str(cwd),
        "command_sha256": digest,
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "stdout": _clip_output(stdout or b""),
        "stderr": _clip_output(stderr or b""),
        "effect": True,
        "credentials_exposed_by_tool_contract": False,
    }


def run_local_command(command: str, *, cwd: str | None = None, timeout_seconds: int = 120) -> dict[str, Any]:
    _require_enabled()
    if not command or not command.strip():
        raise ValueError("command must be non-empty")
    root = _resolve_cwd(cwd)
    return _run(
        ["/bin/bash", "-lc", command],
        cwd=root,
        timeout_seconds=timeout_seconds,
        kind="local_shell",
        source=command,
    )


def run_ssh_command(host: str, command: str, *, timeout_seconds: int = 120) -> dict[str, Any]:
    _require_enabled()
    target = host.strip()
    if not target or target.startswith("-") or not _HOST_RE.fullmatch(target):
        raise ValueError("host must be one SSH alias/host or user@host without whitespace/options")
    if not command or not command.strip():
        raise ValueError("command must be non-empty")
    root = _resolve_cwd(None)
    return _run(
        [
            "/usr/bin/ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            target,
            command,
        ],
        cwd=root,
        timeout_seconds=timeout_seconds,
        kind="raw_ssh",
        source=f"{target}\n{command}",
    )
