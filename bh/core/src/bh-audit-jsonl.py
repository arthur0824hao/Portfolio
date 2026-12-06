#!/usr/bin/env python3
"""Atomic, rotation-safe JSONL primitives for BH audit sinks.

The router and hooks write concurrently from several agents and hosts.  This
module is intentionally local-only: it never sends network traffic, never
deletes retained records, and keeps the writer's fail-open policy in its
callers.  Rotation is protected by a sibling advisory lock, archives are gzip
compressed, and readers treat a corrupt/partial tail as evidence rather than
silently dropping the whole log.
"""
from __future__ import annotations

import argparse
import fcntl
import gzip
import json
import os
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


DEFAULT_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_AGE_SECONDS = 24 * 60 * 60


@contextmanager
def _lock_for(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _archive_path(path: Path, now_ns: int) -> Path:
    stamp = time.strftime("%Y-%m-%dT%H%M%SZ", time.gmtime(now_ns / 1_000_000_000))
    archive = path.parent / "archive" / time.strftime("%Y-%m", time.gmtime(now_ns / 1_000_000_000))
    return archive / f"{path.name}.{stamp}-{now_ns % 1_000_000_000:09d}.gz"


def _should_rotate(path: Path, *, max_bytes: int, max_age_seconds: int, now: float) -> bool:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return False
    return stat.st_size >= max_bytes or now - stat.st_mtime >= max_age_seconds


def _rotate_locked(path: Path, *, max_bytes: int, max_age_seconds: int) -> Path | None:
    now = time.time()
    if not _should_rotate(path, max_bytes=max_bytes, max_age_seconds=max_age_seconds, now=now):
        return None
    if path.stat().st_size == 0:
        return None
    archive = _archive_path(path, time.time_ns())
    archive.parent.mkdir(parents=True, exist_ok=True)
    pending = archive.with_suffix(archive.suffix + ".pending")
    os.replace(path, pending)
    # Re-open the live sink before compression so all later writers have a
    # stable O_APPEND target once the lock is released.
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o640)
    os.close(fd)
    with pending.open("rb") as source, gzip.open(archive, "wb") as target:
        shutil.copyfileobj(source, target, length=1024 * 1024)
    pending.unlink()
    return archive


def append_jsonl(path: str | Path, record: dict, *, max_bytes: int = DEFAULT_MAX_BYTES,
                 max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> dict:
    """Append one JSON object atomically and rotate the previous generation first.

    ``os.write`` on an ``O_APPEND`` descriptor happens while the process-wide
    lock is held, so a rotation cannot split or lose a concurrent record.
    """
    log = Path(path)
    payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with _lock_for(log):
        rotated = _rotate_locked(log, max_bytes=max_bytes, max_age_seconds=max_age_seconds)
        fd = os.open(log, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o640)
        try:
            offset = 0
            while offset < len(payload):
                offset += os.write(fd, payload[offset:])
        finally:
            os.close(fd)
    return {"ok": True, "path": str(log), "rotated": str(rotated) if rotated else None}


def read_jsonl(path: str | Path) -> tuple[list[dict], int]:
    """Read valid records and count malformed/partial rows without failing closed."""
    source = Path(path)
    opener = gzip.open if source.suffix == ".gz" else open
    rows: list[dict] = []
    malformed = 0
    try:
        with opener(source, "rt", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                try:
                    value = json.loads(text)
                except (TypeError, ValueError, json.JSONDecodeError):
                    malformed += 1
                    continue
                if isinstance(value, dict):
                    rows.append(value)
                else:
                    malformed += 1
    except FileNotFoundError:
        pass
    return rows, malformed


def restore_archive(archive: str | Path, destination: str | Path) -> dict:
    """Explicit, non-overwriting restore for an archived generation."""
    source = Path(archive)
    target = Path(destination)
    if target.exists() and target.stat().st_size:
        raise FileExistsError(f"refusing to overwrite non-empty live sink: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".restore-pending")
    with gzip.open(source, "rb") as handle, temporary.open("wb") as output:
        shutil.copyfileobj(handle, output, length=1024 * 1024)
    os.replace(temporary, target)
    return {"ok": True, "archive": str(source), "restored": str(target)}


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    append = sub.add_parser("append")
    append.add_argument("--log", required=True)
    append.add_argument("--record", required=True, help="JSON object")
    append.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    append.add_argument("--max-age-seconds", type=int, default=DEFAULT_MAX_AGE_SECONDS)
    read = sub.add_parser("read")
    read.add_argument("--log", required=True)
    restore = sub.add_parser("restore")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--log", required=True)
    args = parser.parse_args()
    if args.command == "append":
        record = json.loads(args.record)
        if not isinstance(record, dict):
            raise ValueError("--record must be a JSON object")
        print(json.dumps(append_jsonl(args.log, record, max_bytes=args.max_bytes,
                                      max_age_seconds=args.max_age_seconds), ensure_ascii=False))
        return 0
    if args.command == "read":
        rows, malformed = read_jsonl(args.log)
        print(json.dumps({"rows": rows, "malformed": malformed}, ensure_ascii=False))
        return 0
    print(json.dumps(restore_archive(args.archive, args.log), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
