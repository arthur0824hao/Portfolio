"""bh-engine log module: append-only JSONL journal shared by the Workbench router and every sentinel.

Shape follows the handoff v4.3 stage journal (PR #2038): one JSON object per line, schema-tagged, file
mode 0600 under a 0700 directory, safe telemetry only — kinds, refs, return codes, durations, counts and
digests. Raw argv / stdout / stderr / bodies / tokens never enter the journal (they may live, bounded and
redacted, in bh_engine.actions.result; the journal is the audit trail, not the transcript).

Files (per machine, because $HOME is NFS-shared between hosts):
  ~/.local/state/bh/bh-engine/journal/global.jsonl              written by the Workbench router (prime)
  ~/.local/state/bh/bh-engine/journal/sentinel-<machine>.jsonl  written by that machine's sentinel
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "bh-engine-bus-event/v1"
JOURNAL_ROOT = Path(os.environ.get("BH_ENGINE_JOURNAL_ROOT") or Path.home() / ".local/state/bh/bh-engine/journal")
RAW_KEYS = frozenset({"stdout_tail", "stderr_tail", "stdout", "stderr", "argv", "args", "env", "body", "text",
                      "token", "authorization", "secret", "password", "private_key"})
MAX_STR = 200
KINDS = ("machine.registered", "sentinel.online", "sentinel.start", "sentinel.stop",
         "action.enqueued", "action.claimed", "action.done", "action.failed", "action.expired",
         "verb.start", "verb.end", "verb.refused", "result.acknowledged", "result.unconfirmed",
         "transport.error", "transport.recovered")


def digest(obj: Any) -> str:
    raw = obj if isinstance(obj, (bytes, bytearray)) else json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def safe_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Drop raw fields, keep telemetry, bound every string. Never raises."""
    out: dict[str, Any] = {}
    for k, v in (payload or {}).items():
        if k in RAW_KEYS:
            continue
        if isinstance(v, str):
            out[k] = v if len(v) <= MAX_STR else v[:MAX_STR] + "…"
        elif isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, (list, tuple)):
            out[k] = [x if isinstance(x, (int, float, bool)) or x is None else str(x)[:MAX_STR] for x in list(v)[:20]]
        elif isinstance(v, dict):
            out[k] = safe_payload(v)
        else:
            out[k] = str(v)[:MAX_STR]
    return out


def event(kind: str, actor: str, *, machine_id: str | None = None, ref: str | None = None,
          level: str = "info", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int((time.time() % 1) * 1000):03d}Z",
        "host": socket.gethostname().split(".")[0],
        "kind": kind,
        "actor": actor,
        "machine_id": machine_id,
        "ref": ref,
        "level": level if level in ("info", "warn", "error") else "info",
        "payload": safe_payload(payload),
    }


def _secure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def append(path: Path, ev: dict[str, Any]) -> bool:
    """Append one line. Returns False (never raises) if the journal is unwritable."""
    try:
        _secure_dir(path.parent)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def global_path() -> Path:
    return JOURNAL_ROOT / "global.jsonl"


def sentinel_path(machine_id: str) -> Path:
    safe = "".join(c for c in machine_id if c.isalnum() or c in "-_") or "unknown"
    return JOURNAL_ROOT / f"sentinel-{safe}.jsonl"


def tail(path: Path, n: int = 50) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-max(1, n):]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"schema": SCHEMA, "kind": "journal.malformed-line", "level": "warn", "payload": {"len": len(line)}})
    return out


def leak_check(events: Iterable[dict[str, Any]]) -> list[str]:
    """PAT helper: names of raw keys found anywhere in event payloads (empty == clean)."""
    found: list[str] = []
    def walk(d: Any, prefix: str = "") -> None:
        if isinstance(d, dict):
            for k, v in d.items():
                if k in RAW_KEYS:
                    found.append(prefix + k)
                walk(v, prefix + k + ".")
    for ev in events:
        walk(ev.get("payload", {}))
    return found
