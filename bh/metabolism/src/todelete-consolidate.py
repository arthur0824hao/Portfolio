#!/usr/bin/env python3
"""Consolidate explicit old holding directories into the single Work/_to_delete."""
import argparse
import ctypes
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from runtime_custody import lock_refusal, review

DIGEST = re.compile(r"[0-9a-f]{64}")
AT_FDCWD = -100
RENAME_NOREPLACE = 1


def bytes_json(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def fingerprint(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns]


def fixed_directory(path):
    return path.is_absolute() and path.resolve() == path and stat.S_ISDIR(path.lstat().st_mode)


def holding_name(name):
    return name == "_to_delete" or name.startswith("_to_delete-")


def classify(source, work, home, lock_watch=None):
    if not source.is_absolute() or ".." in source.parts:
        return None, "EXACT_ABSOLUTE_PATH_REQUIRED"
    herdr = home / ".config" / "herdr"
    if source.is_relative_to(herdr) or herdr.is_relative_to(source):
        return None, "HERDR_RUNTIME_CUSTODY"
    if source == work / "_to_delete" or source.is_relative_to(work / "_to_delete"):
        return None, "ALREADY_ON_CANONICAL_HOLDING_SURFACE"
    if not holding_name(source.name) or not (source.is_relative_to(work) or source == home / "_to_delete"):
        return None, "UNREGISTERED_HOLDING_PATH"
    why, size = review(source, home, strict=True, lock_watch=lock_watch)
    if why:
        return None, why
    if not fixed_directory(source):
        return None, "EXPECTED_REAL_HOLDING_DIRECTORY"
    if source.lstat().st_dev != work.lstat().st_dev:
        return None, "CROSS_DEVICE"
    return {"source": str(source), "fingerprint": fingerprint(source.lstat()), "bytes": size}, None


def plan(work, candidates, lock_watch=None):
    approved, refused = [], []
    unique = sorted(set(candidates))
    for source in unique:
        try:
            watched = None if lock_watch is None else lock_watch.setdefault(source, set())
            row, issue = classify(source, work, Path.home(), watched)
        except OSError:
            issue, row = "UNKNOWN_CANDIDATE_READ", None
        if issue:
            refused.append({"source": str(source), "reason": issue})
        else:
            approved.append(row)
    if any(a != b and a.is_relative_to(b) for a in unique for b in unique):
        refused.append({"source": "batch", "reason": "OVERLAPPING_CANDIDATES"})
    basis = {"work": str(work), "items": approved, "refused": refused}
    return {**basis, "plan_sha256": sha256(bytes_json(basis)).hexdigest()}


def rename(source, target):
    motor = ctypes.CDLL(None, use_errno=True).renameat2
    if motor(AT_FDCWD, os.fsencode(source), AT_FDCWD, os.fsencode(target), RENAME_NOREPLACE):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


def save(path, document):
    with NamedTemporaryFile(dir=path.parent, prefix=".manifest-", delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(bytes_json(document))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def checked_target(row):
    target = Path(row["target"])
    found = target.lstat()
    return fingerprint(found)[:3] == row["fingerprint"][:3]


def apply(work, candidates, expected):
    if not DIGEST.fullmatch(expected):
        raise ValueError("exact-preview-digest-required")
    holding = work / "_to_delete"
    if holding.exists() and not fixed_directory(holding):
        raise ValueError("unsafe-canonical-holding-root")
    report = plan(work, candidates)
    old = holding / "consolidated" / expected / "MANIFEST.json"
    if old.is_file() and old.resolve() == old:
        prior = json.loads(old.read_text())
        if (prior.get("state") == "MOVED" and prior.get("plan_sha256") == expected
                and sorted(row["source"] for row in prior["items"]) == sorted(set(map(str, candidates)))
                and all(not Path(row["source"]).exists() and checked_target(row) for row in prior["items"])):
            return {**prior, "reused": True}
        raise ValueError("prior-receipt-requires-reconciliation")
    if report["refused"]:
        return {**report, "state": "REFUSED", "moved": 0}
    if report["plan_sha256"] != expected:
        return {**report, "state": "PREVIEW_CHANGED", "moved": 0}

    holding.mkdir(exist_ok=True)
    if not fixed_directory(holding) or holding.stat().st_dev != work.stat().st_dev:
        raise ValueError("unsafe-canonical-holding-root")
    lock_path = holding / ".consolidation.lock"
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "r+b") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("invalid-consolidation-lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock_watch = {}
        latest = plan(work, candidates, lock_watch)
        if latest["plan_sha256"] != expected or latest["refused"]:
            return {**latest, "state": "PREVIEW_CHANGED", "moved": 0}
        parent = holding / "consolidated"
        parent.mkdir(exist_ok=True)
        if not fixed_directory(parent):
            raise ValueError("unsafe-consolidation-root")
        batch = parent / expected
        batch.mkdir()
        manifest = batch / "MANIFEST.json"
        items = [{**row, "target": str(batch / f"{seq:04d}-{Path(row['source']).name}")}
                 for seq, row in enumerate(report["items"], 1)]
        record = {**report, "schema": "bh/todelete-relocate/v2", "state": "PREPARED",
                  "at": datetime.now(timezone.utc).isoformat(), "items": items, "moved": 0,
                  "restore": "each target maps to its named source; refuse a replacement of any existing entry"}
        save(manifest, record)
        moved = []
        try:
            for item in items:
                src, dst = Path(item["source"]), Path(item["target"])
                if fingerprint(src.lstat()) != item["fingerprint"]:
                    raise ValueError("preimage-changed")
                reason = lock_refusal(lock_watch[src])
                if reason:
                    raise ValueError(reason)
                rename(src, dst)
                moved.append(item)
                if not checked_target(item):
                    raise ValueError("destination-identity-mismatch")
        except (OSError, ValueError) as exc:
            pending = []
            for row in reversed(moved):
                try:
                    if not checked_target(row):
                        raise ValueError("destination-identity-mismatch")
                    rename(Path(row["target"]), Path(row["source"]))
                except (OSError, ValueError):
                    pending.append(row)
            record.update(state="RECONCILIATION_REQUIRED" if pending else "ROLLED_BACK",
                          moved=len(pending), failure=type(exc).__name__, failure_reason=str(exc), pending=pending)
        else:
            record.update(state="MOVED", moved=len(moved))
        save(manifest, record)
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--candidate", type=Path, action="append", required=True,
                        help="Exact old holding directory. May be repeated; no tree-wide discovery.")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expect-plan", default="")
    args = parser.parse_args()
    try:
        if not fixed_directory(args.work):
            raise ValueError("exact-local-work-root-required")
        answer = apply(args.work, args.candidate, args.expect_plan) if args.apply else plan(args.work, args.candidate)
        if not args.apply:
            answer.update(state="REFUSED" if answer["refused"] else "PREVIEW", moved=0)
    except (OSError, ValueError, KeyError) as error:
        answer = {"state": "REFUSED", "reason": str(error), "moved": 0}
    print(bytes_json(answer).decode(), end="")
    return 0 if answer["state"] in {"PREVIEW", "MOVED"} else 3


if __name__ == "__main__":
    raise SystemExit(main())
