#!/usr/bin/env python3
"""Read-only capsule/notes/transcript projection over Work-memory."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

from source_pointer import project_pointer, validate_pointer

WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))).resolve()
MEM_PY = WORK_ROOT / "Project/BH-skills/skills/system/skill-system-memory/scripts/mem.py"


def load_mem_module() -> Any:
    spec = importlib.util.spec_from_file_location("bh_memory_mem_timescale", MEM_PY)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load canonical mem.py: {MEM_PY}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def refs_from_metadata(metadata: Any) -> list[str]:
    if not isinstance(metadata, dict):
        return []
    refs: list[str] = []
    for value in (metadata.get("refs"), metadata.get("source_entry_ids")):
        if isinstance(value, list):
            refs.extend(str(item) for item in value if item is not None)
    provenance = metadata.get("provenance")
    if isinstance(provenance, dict) and isinstance(provenance.get("source_entry_ids"), list):
        refs.extend(str(item) for item in provenance["source_entry_ids"] if item is not None)
    return list(dict.fromkeys(refs))


def excerpt(value: Any, limit: int = 1200) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def item(row: tuple[Any, ...], *, include_content: bool) -> dict[str, Any]:
    memory_id, memory_type, category, title, content, metadata, created_at, updated_at, importance = row
    record: dict[str, Any] = {
        "memory_id": memory_id,
        "memory_type": str(memory_type),
        "category": category,
        "title": title,
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at),
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else str(updated_at),
        "importance": float(importance) if importance is not None else None,
        "source_entry_ids": refs_from_metadata(metadata),
    }
    if include_content:
        record["content"] = excerpt(content)
    pointer = pointer_from_metadata(metadata)
    projected = project_pointer(pointer) if pointer is not None else None
    if projected is not None:
        record["source_pointer"] = projected
    return record


def projection(rows_capsule: list[tuple[Any, ...]], rows_notes: list[tuple[Any, ...]], rows_transcript: list[tuple[Any, ...]]) -> dict[str, Any]:
    transcript: list[dict[str, Any]] = []
    for row in rows_transcript:
        record = item(row, include_content=False)
        pointer = record.pop("source_pointer", None)
        raw_pointer = pointer_from_metadata(row[5])
        validation = validate_pointer(raw_pointer) if raw_pointer is not None else {"ok": False, "reason": "invalid_pointer", "detail": "source_pointer is missing"}
        if pointer is not None:
            record["source_pointer"] = pointer
        record["rehydratable_shape"] = validation["ok"]
        if not validation["ok"]:
            record["source_pointer_error"] = validation["reason"]
        transcript.append(record)
    return {
        "schema": "bh-memory-timescale/v1",
        "canonical_store": "Work-memory",
        "read_only": True,
        "raw_transcript_copy": False,
        "capsule": {"description": "working/episodic session projection", "items": [item(row, include_content=True) for row in rows_capsule]},
        "notes": {"description": "semantic/procedural durable projection", "items": [item(row, include_content=True) for row in rows_notes]},
        "transcript": {"description": "typed source pointers only; raw source is rehydrated on demand", "items": transcript},
        "counts": {"capsule": len(rows_capsule), "notes": len(rows_notes), "transcript": len(transcript)},
    }


def run_self_test() -> int:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    pointer = {"version": "bh-source-pointer/v1", "kind": "artifact", "locator": {"root": "Work", "path": ".bh/artifacts/example.md"}, "sha256": "0" * 64, "visibility": "shared", "retention_class": "live", "observed_at": now.isoformat()}
    rows = [(1, "working", "session", "capsule", "working recap", {"refs": ["src-1"]}, now, now, 5)]
    notes = [(2, "semantic", "canon", "note", "durable note", {}, now, now, 9)]
    transcript = [(3, "episodic", "source", "turn", "raw must not appear", {"source_pointer": pointer}, now, now, 4)]
    result = projection(rows, notes, transcript)
    checks = [
        result["read_only"] is True,
        result["raw_transcript_copy"] is False,
        result["counts"] == {"capsule": 1, "notes": 1, "transcript": 1},
        "content" not in result["transcript"]["items"][0],
        result["transcript"]["items"][0]["rehydratable_shape"] is True,
    ]
    leaked = dict(pointer, provenance={"raw_transcript": "NESTED_MUST_NOT_PROJECT"})
    provenance_type = dict(pointer, provenance={"memory_id": "not-an-integer"})
    path_escape = dict(pointer, locator={"root": "Work", "path": ".bh/artifacts/../sentinel-log/escape.log"})
    invalid = dict(pointer)
    invalid.pop("sha256")
    selector_leaked = dict(pointer, selector={"line_start": 1, "line_end": 1, "raw_transcript": "SELECTOR_MUST_NOT_PROJECT"})
    invalid_result = projection([], [], [(4, "episodic", "source", "invalid", "raw", {"source_pointer": invalid}, now, now, 4), (5, "episodic", "source", "leak", "raw", {"source_pointer": leaked}, now, now, 4), (6, "episodic", "source", "selector-leak", "raw", {"source_pointer": selector_leaked}, now, now, 4), (7, "episodic", "source", "provenance-type", "raw", {"source_pointer": provenance_type}, now, now, 4), (8, "episodic", "source", "path-escape", "raw", {"source_pointer": path_escape}, now, now, 4)])
    checks.extend([
        "raw_transcript" not in invalid_result["transcript"]["items"][1].get("source_pointer", {}),
        invalid_result["transcript"]["items"][0]["rehydratable_shape"] is False,
        invalid_result["transcript"]["items"][1]["rehydratable_shape"] is False,
        invalid_result["transcript"]["items"][2]["rehydratable_shape"] is False,
        invalid_result["transcript"]["items"][3]["rehydratable_shape"] is False,
        invalid_result["transcript"]["items"][4]["rehydratable_shape"] is False,
    ])
    if all(checks):
        print(f"MEMORY-TIMESCALE SELF-TEST PASS ({len(checks)}/{len(checks)})")
        return 0
    print(f"MEMORY-TIMESCALE SELF-TEST FAIL ({sum(checks)}/{len(checks)})", file=sys.stderr)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Work-memory capsule/notes/transcript projection")
    parser.add_argument("--query", default="", help="optional title/content filter")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--json", action="store_true", help="emit structured JSON (default)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return run_self_test()
    if args.limit < 1 or args.limit > 50:
        print(json.dumps({"ok": False, "status": "usage_error", "detail": "limit must be 1..50"}), file=sys.stderr)
        return 2
    try:
        mem = load_mem_module()
        conn, source, error = mem._safe_connect(all_scopes=True)
        if conn is None:
            print(json.dumps({"ok": False, "status": "backend_failed", "source": source, "detail": error}), file=sys.stderr)
            return 3
        query = args.query.strip()
        pattern = f"%{query}%"
        where = "deleted_at IS NULL AND (%s = '' OR title ILIKE %s OR content ILIKE %s)"
        select = "SELECT id, memory_type::text, category, title, content, metadata, created_at, updated_at, importance_score FROM agent_memories WHERE "
        sql_capsule = select + where + " AND memory_type IN ('working','episodic') ORDER BY created_at DESC LIMIT %s"
        sql_notes = select + where + " AND memory_type IN ('semantic','procedural') ORDER BY importance_score DESC NULLS LAST, updated_at DESC LIMIT %s"
        sql_transcript = select + "deleted_at IS NULL AND (metadata->'source_pointer' IS NOT NULL OR metadata->'provenance'->'source_pointer' IS NOT NULL) AND (%s = '' OR title ILIKE %s OR content ILIKE %s) ORDER BY updated_at DESC LIMIT %s"
        with conn.cursor() as cur:
            cur.execute(sql_capsule, (query, pattern, pattern, args.limit))
            capsule_rows = cur.fetchall()
            cur.execute(sql_notes, (query, pattern, pattern, args.limit))
            notes_rows = cur.fetchall()
            cur.execute(sql_transcript, (query, pattern, pattern, args.limit))
            transcript_rows = cur.fetchall()
        conn.close()
        print(json.dumps(projection(capsule_rows, notes_rows, transcript_rows), ensure_ascii=False, default=str, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "status": "projection_failed", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
