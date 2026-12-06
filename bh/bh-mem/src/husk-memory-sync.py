#!/usr/bin/env python3
"""husk-memory-sync.py — bring CC-husk-local memory (`~/.claude/projects/<proj>/memory/*.md`) into the
shared Work-memory PG (`bh memory`), so codex/opencode husks (Shrike, Kestrel, Wren, ...) can see it too.

WHY (Arthur 2026-08-05, verbatim): 「我希望你們盡量不要用你們husk自己的 因為這樣用其他husk的agent怎麼辦?
我的管理也會有困難 另一個是agent心理學的問題吧」— Woodpecker's 200 memory files live at a path only the
Claude Code harness reads at SessionStart. Shrike (codex), Kestrel (opencode) and Wren (codex) cannot see
any of it. The shared layer everyone CAN reach is PG (`bh memory` / mem.py, DB=Work-memory).

DESIGN — read/write split, deliberately asymmetric:
  * READS (idempotency lookups) go straight at PostgreSQL via psycopg2, read-only (`SET SESSION
    CHARACTERISTICS ... READ ONLY` on the connection). `bh memory search`/`--tag` was measured live on
    2026-08-05 to degrade under load ("canceling statement due to statement timeout" on two plain-English
    queries in the same session that produced this script) — the idempotency check is the one thing that
    MUST NOT be allowed to silently miss a row, so it does not ride the same degraded FTS/trigram path.
    An exact `tags @> ARRAY[...]` containment lookup uses the GIN index on `agent_memories.tags`
    (idx_am_tags) and does not depend on FTS/trigram health at all.
  * WRITES (create/update) shell out to the officially-blessed `bh-memory.sh store` / `... update` CLI
    (mem.py), so every existing validation/hygiene/tag-namespace-building rule in that 6700-line file
    still applies to what we write (state-fact gate, arthur-canon coercion, dollar-corruption guard,
    canonical tag builder, etc.) — this script does not re-implement or bypass any of that.

IDEMPOTENCY KEY: a tag `husk-md:<frontmatter-name>` on the PG row, added by THIS tool (see
`--ref`-style provenance tags below). Local file identity never lives in the title (titles come from a
human-editable `description` field and can legitimately change) — it lives in the tag, which this tool
alone writes and later re-reads verbatim (after passing it through the exact same canonicalization mem.py
applies at store time, so the two agree by construction, not by luck).

ABSOLUTE RULES (Arthur/Woodpecker dispatch, 2026-08-05):
  * NEVER edit/delete a local .md file — the CC harness injects it at SessionStart; touching it risks
    Woodpecker's own memory.
  * NEVER touch a PG row this tool did not create (no `husk-md:` tag on it) — `plan`/`apply` MUST refuse
    with `conflict` and take no action.

Subcommands:
  plan            read-only: classify every local file as create/update/skip/conflict, print+optionally
                  save a JSON report. Writes nothing.
  apply --yes     re-derive the plan against live PG and act on it (create/update only; conflicts and
                  parse-errors are reported, never force-written).
  status          how many local files are in sync, how many are behind, last sync timestamp.

Run PAT: WORK_ROOT=$PWD bh .bh/scripts/tests/husk-memory-sync-ncs.py
"""
from __future__ import annotations

import argparse
import json
import re
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

# --------------------------------------------------------------------------------------------------------
# Constants mirrored from Project/BH-skills/skills/system/skill-system-memory/scripts/mem.py as of 2026-08-05
# (verified by reading the live file, not guessed). If mem.py's tag canonicalization or type-alias table
# ever drifts from this copy, the post-write existence-verify in apply() below fails LOUD (raises) instead
# of silently mismatching — it does not depend on this copy staying perfectly in sync forever.
# --------------------------------------------------------------------------------------------------------
_TAG_SYNONYMS: dict[str, str] = {
    "rootcause": "root-cause",
    "root_cause": "root-cause",
    "rca": "root-cause",
    "troubleshooting": "debug",
    "troubleshoot": "debug",
    "debugging": "debug",
    "cicd": "pipeline",
    "ci-cd": "pipeline",
    "qa": "test",
}

# mem.py MEMORY_TYPE_ALIASES: agent-vocab (user/feedback/project/reference/...) -> PG memory_type enum.
_MEMORY_TYPE_ALIASES: dict[str, str] = {
    "user": "semantic", "reference": "semantic", "project": "semantic", "fact": "semantic",
    "feedback": "procedural", "guide": "procedural", "note": "episodic", "event": "episodic",
}
_VALID_PG_MEMORY_TYPES = {"working", "episodic", "semantic", "procedural"}

SOURCE_HUSK = "cc"
SOURCE_SEAT = "woodpecker"
DEFAULT_IMPORTANCE = 3.0  # conservative low-mid: keeps 200 imported rows from crowding out others'
                          # importance-sorted rankings (bh memory canon filters importance>=9; `list`/
                          # `sync_memory_to_md.sh` Long.md sorts importance DESC). Still > 0 so these are
                          # real, findable memories, not noise-floor.
DEFAULT_SCOPE = "project"       # durable Work-wide knowledge, not session-transient
DEFAULT_VISIBILITY = "shared"   # the entire point of this tool: visible to other seats' visitor roles
TITLE_MAX_LEN = 200

DEFAULT_MEMORY_DIR = Path(
    "/datas/node-x/arthur0824hao/.claude/projects/-datas-node-x-arthur0824hao-Work/memory"
)
EXCLUDE_FILES = {"MEMORY.md"}  # index file, not a memory document (no frontmatter)

WORK_ROOT = Path(os.environ.get("WORK_ROOT") or "<WORK_ROOT>")


class FrontmatterError(Exception):
    """Frontmatter could not be parsed even by the lenient recovery path — reported, never silently
    skipped (BH-PAT case e)."""


class SyncError(Exception):
    """A PG write or an idempotency read behaved unexpectedly (ambiguous tag match, backend failure)."""


# ============================================================================================================
# Tag canonicalization (mirrors mem.py's _normalize_tag_piece / _canonicalize_tag exactly)
# ============================================================================================================
def _normalize_tag_piece(piece: str) -> str:
    normalized = piece.strip().casefold().replace("_", "-").replace(" ", "-")
    normalized = "-".join(part for part in normalized.split("-") if part)
    return _TAG_SYNONYMS.get(normalized, normalized)


def canonicalize_tag(tag: str) -> str:
    raw = tag.strip()
    if not raw:
        return ""
    if ":" in raw:
        prefix, value = raw.split(":", 1)
        p = _normalize_tag_piece(prefix)
        v = _normalize_tag_piece(value)
        if not p or not v:
            return ""
        return f"{p}:{v}"
    return _normalize_tag_piece(raw)


def canon_memory_type(local_type: str) -> str:
    mt = str(local_type or "").strip().lower()
    return _MEMORY_TYPE_ALIASES.get(mt, mt)


# ============================================================================================================
# Frontmatter parsing — strict YAML first, lenient line-based recovery second (real 2026-08-05 corpus has 3
# files with an unquoted ':' inside `description:` that trips strict yaml.safe_load; these are genuinely
# readable by a human and by this recovery path, so they sync instead of being falsely flagged broken).
# ============================================================================================================
def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return v[1:-1]
    return v


def _recover_frontmatter_fields(fm_lines: list[str]) -> dict[str, Any]:
    """Best-effort scalar extraction for frontmatter that fails strict YAML parsing. Only understands the
    two-level shape actually used by these files: top-level `key: value` lines, and one `metadata:` block
    with 2-space-indented `key: value` children. Does not attempt full YAML semantics."""
    result: dict[str, Any] = {}
    metadata: dict[str, Any] = {}
    in_metadata = False
    for raw in fm_lines:
        if not raw.strip():
            continue
        if not raw[0].isspace():
            if ":" not in raw:
                continue
            key, _, rest = raw.partition(":")
            key = key.strip()
            rest = rest.strip()
            if key == "metadata" and rest == "":
                in_metadata = True
                continue
            in_metadata = False
            result[key] = _unquote(rest)
        elif in_metadata:
            stripped = raw.strip()
            if ":" not in stripped:
                continue
            key, _, rest = stripped.partition(":")
            metadata[key.strip()] = _unquote(rest.strip())
    result["metadata"] = metadata
    return result


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Returns ({"name","description","type"}, body). Raises FrontmatterError on unrecoverable failure —
    per spec this must be a loud, explicit error, never a silent skip."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise FrontmatterError("file does not start with a '---' frontmatter delimiter")
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        raise FrontmatterError("missing closing '---' frontmatter delimiter")
    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1:])
    fm_text = "\n".join(fm_lines)

    data: Optional[dict[str, Any]] = None
    try:
        loaded = yaml.safe_load(fm_text)
        if isinstance(loaded, dict):
            data = loaded
    except yaml.YAMLError:
        data = None
    if data is None:
        data = _recover_frontmatter_fields(fm_lines)

    name = data.get("name")
    description = data.get("description")
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    # Two real frontmatter shapes coexist in the live corpus (verified 2026-08-05, 30/200 files use the
    # older one): `metadata.type: <t>` (current convention) and a flat top-level `type: <t>` (no
    # `metadata:` wrapper at all, predates it). Accept either, nested takes precedence if somehow both
    # are present.
    mtype = (metadata.get("type") if isinstance(metadata, dict) else None) or data.get("type")

    if not isinstance(name, str) or not name.strip():
        raise FrontmatterError("missing/empty 'name' field in frontmatter")
    if not isinstance(description, str) or not description.strip():
        raise FrontmatterError("missing/empty 'description' field in frontmatter")
    if not isinstance(mtype, str) or not mtype.strip():
        raise FrontmatterError("missing/empty 'type' field (checked both metadata.type and top-level type)")
    if not body.strip():
        raise FrontmatterError("empty body (nothing after frontmatter)")

    return {"name": name.strip(), "description": description.strip(), "type": mtype.strip()}, body


# ============================================================================================================
# Local file discovery + record derivation
# ============================================================================================================
@dataclass
class LocalMemory:
    path: Path
    rel_name: str
    name: str
    description: str
    local_type: str
    body: str


def discover_local_memories(memory_dir: Path) -> tuple[list[LocalMemory], list[dict[str, str]]]:
    """Returns (parsed_ok, errors). Never raises for a single bad file — collects it into `errors`."""
    if not memory_dir.is_dir():
        raise SyncError(f"memory dir not found: {memory_dir}")
    parsed: list[LocalMemory] = []
    errors: list[dict[str, str]] = []
    for path in sorted(memory_dir.glob("*.md")):
        if path.name in EXCLUDE_FILES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append({"file": path.name, "error": f"read failed: {exc}"})
            continue
        try:
            fm, body = parse_frontmatter(text)
        except FrontmatterError as exc:
            errors.append({"file": path.name, "error": str(exc)})
            continue
        parsed.append(
            LocalMemory(
                path=path,
                rel_name=path.name,
                name=fm["name"],
                description=fm["description"],
                local_type=fm["type"],
                body=body,
            )
        )
    return parsed, errors


def build_record(lm: LocalMemory) -> dict[str, Any]:
    """Pure function: local file -> the exact fields we intend to write to PG. Raises FrontmatterError if
    metadata.type does not map to a known PG memory_type (defensive: current corpus is only
    user/feedback/project/reference, all of which map cleanly)."""
    truncated = len(lm.description) > TITLE_MAX_LEN
    if truncated:
        title = lm.description[: TITLE_MAX_LEN - 1].rstrip() + "…"
        # Truncation must never lose data: the full untruncated description is preserved in the body.
        content = f"[full-title] {lm.description}\n\n{lm.body}".strip()
    else:
        title = lm.description
        content = lm.body.strip()

    memory_type = canon_memory_type(lm.local_type)
    if memory_type not in _VALID_PG_MEMORY_TYPES:
        raise FrontmatterError(
            f"metadata.type={lm.local_type!r} does not map to a known PG memory_type "
            f"(canon={memory_type!r}, expected one of {sorted(_VALID_PG_MEMORY_TYPES)})"
        )

    husk_tag = canonicalize_tag(f"husk-md:{lm.name}")
    if not husk_tag:
        raise FrontmatterError(f"frontmatter name {lm.name!r} canonicalized to an empty tag")

    tags = [
        husk_tag,
        canonicalize_tag(f"husk:{SOURCE_HUSK}"),
        canonicalize_tag(f"seat:{SOURCE_SEAT}"),
        canonicalize_tag(f"source-path:{lm.rel_name}"),
    ]
    tags = [t for t in tags if t]

    return {
        "name": lm.name,
        "rel_name": lm.rel_name,
        "husk_tag": husk_tag,
        "title": title,
        "content": content,
        "category": lm.local_type,
        "memory_type": memory_type,
        "tags_csv": ",".join(tags),
        "truncated": truncated,
    }


# ============================================================================================================
# PG access layer — abstract so PAT can inject a fully in-memory fake (no real DB touched in tests).
# ============================================================================================================
class PgBackend:
    def find_by_tag(self, tag: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def find_by_title(self, title: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def store(
        self, *, memory_type: str, category: str, title: str, tags_csv: str,
        importance: float, content: str, scope: str, visibility: str,
    ) -> None:
        raise NotImplementedError

    def update(
        self, memory_id: int, *, title: str, category: str, memory_type: str,
        content: str, tags_csv: str, importance: float,
    ) -> None:
        raise NotImplementedError


class LivePgBackend(PgBackend):
    """Production backend. Reads: direct read-only psycopg2 (bypasses the degraded search/FTS path).
    Writes: shell out to bh-memory.sh (mem.py) — the officially blessed write path with all its
    validation intact."""

    def __init__(self, work_root: Path = WORK_ROOT):
        self.work_root = Path(work_root)
        self.bh_memory_sh = self.work_root / ".bh/scripts/memory/bh-memory.sh"
        if not self.bh_memory_sh.exists():
            raise SyncError(f"bh-memory.sh not found at {self.bh_memory_sh}")
        self._conn = None

    def _connection(self):
        if self._conn is None:
            import psycopg2  # local import: PAT never needs this dependency at all

            db = os.environ.get("SKILL_PGDATABASE", "").strip()
            ambient = os.environ.get("PGDATABASE", "").strip()
            if not db:
                if ambient:
                    raise SyncError(
                        f"ambient PGDATABASE={ambient!r} set but SKILL_PGDATABASE is not — mem.py itself "
                        "refuses to silently ride ambient PGDATABASE (SK-MEM-002); set SKILL_PGDATABASE "
                        "explicitly."
                    )
                raise SyncError("SKILL_PGDATABASE is not set; refusing to guess which DB to read")
            kwargs: dict[str, Any] = {
                "host": os.environ.get("PGHOST", "localhost"),
                "port": int(os.environ.get("PGPORT", "5432")),
                "dbname": db,
                "connect_timeout": 10,
            }
            user = os.environ.get("PGUSER", "").strip()
            if user:
                kwargs["user"] = user
            conn = psycopg2.connect(**kwargs)
            conn.autocommit = True
            with conn.cursor() as cur:
                # Belt-and-suspenders: this connection is READS ONLY, enforced at the session level, not
                # just by convention in this file's method names.
                cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            self._conn = conn
        return self._conn

    def find_by_tag(self, tag: str) -> list[dict[str, Any]]:
        conn = self._connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, category, memory_type::text, content, tags, importance_score, "
                "updated_at::text FROM agent_memories "
                "WHERE deleted_at IS NULL AND tags @> ARRAY[%s]::text[] "
                "ORDER BY id ASC LIMIT 5",
                (tag,),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def find_by_title(self, title: str) -> list[dict[str, Any]]:
        conn = self._connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, category, memory_type::text, tags FROM agent_memories "
                "WHERE deleted_at IS NULL AND title = %s ORDER BY id ASC LIMIT 10",
                (title,),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _run(self, args: list[str], *, input_text: Optional[str] = None) -> str:
        proc = subprocess.run(
            args, input=input_text, capture_output=True, text=True, timeout=60,
        )
        if proc.returncode != 0:
            raise SyncError(
                f"{' '.join(args[:2])} failed rc={proc.returncode} "
                f"stderr={proc.stderr.strip()[:800]!r}"
            )
        return proc.stdout

    def store(
        self, *, memory_type: str, category: str, title: str, tags_csv: str,
        importance: float, content: str, scope: str, visibility: str,
    ) -> None:
        def _args(imp: float) -> list[str]:
            return [
                str(self.bh_memory_sh), "store",
                "--type", memory_type, "--category", category, "--title", title,
                "--tags", tags_csv, "--importance", str(imp),
                "--scope", scope, "--visibility", visibility, "--stdin",
            ]

        try:
            self._run(_args(importance), input_text=content)
        except SyncError as exc:
            # The DB enforces per-type importance floors ("Procedural memory must have importance
            # >= 7.0", SK-MEM-013). 113/200 of the first production run died on exactly this: the
            # conservative 3.0 default is legal for some types and rejected for others. Rather than
            # hard-code a guess per type, read the floor the DB itself names and retry once — the
            # schema's own semantics win over our ranking preference.
            m = re.search(r"importance\s*>=\s*([0-9]+(?:\.[0-9]+)?)", str(exc))
            if not m:
                raise
            floor = float(m.group(1))
            if floor <= importance:
                raise
            self._run(_args(floor), input_text=content)

    def update(
        self, memory_id: int, *, title: str, category: str, memory_type: str,
        content: str, tags_csv: str, importance: float,
    ) -> None:
        args = [
            str(self.bh_memory_sh), "update", str(memory_id),
            "--field", f"title={title}",
            "--field", f"category={category}",
            "--field", f"memory_type={memory_type}",
            "--field", f"tags={tags_csv}",
            "--field", f"importance={importance}",
            "--field", f"content={content}",
        ]
        self._run(args)


# ============================================================================================================
# Plan / apply / status
# ============================================================================================================
@dataclass
class PlanItem:
    name: str
    file: str
    action: str  # create | update | skip | conflict | error
    reason: str = ""
    existing_id: Optional[int] = None
    husk_tag: str = ""


def _row_matches_record(row: dict[str, Any], record: dict[str, Any]) -> bool:
    return (
        (row.get("title") or "") == record["title"]
        and (row.get("category") or "") == record["category"]
        and (row.get("memory_type") or "") == record["memory_type"]
        and (row.get("content") or "") == record["content"]
    )


def plan_one(record: dict[str, Any], backend: PgBackend) -> PlanItem:
    rows = backend.find_by_tag(record["husk_tag"])
    if len(rows) > 1:
        return PlanItem(
            name=record["name"], file=record["rel_name"], action="error",
            reason=f"ambiguous: {len(rows)} PG rows already carry tag {record['husk_tag']!r} "
                   f"(ids={[r['id'] for r in rows]})",
            husk_tag=record["husk_tag"],
        )
    if rows:
        row = rows[0]
        if _row_matches_record(row, record):
            return PlanItem(
                name=record["name"], file=record["rel_name"], action="skip",
                reason="identical (title/category/memory_type/content all match PG)",
                existing_id=row["id"], husk_tag=record["husk_tag"],
            )
        return PlanItem(
            name=record["name"], file=record["rel_name"], action="update",
            reason="local title/category/memory_type/content differs from PG row",
            existing_id=row["id"], husk_tag=record["husk_tag"],
        )

    # No row carries OUR tag yet. Refuse to touch a same-title row that isn't ours.
    foreign = [
        r for r in backend.find_by_title(record["title"])
        if not any(str(t).startswith("husk-md:") for t in (r.get("tags") or []))
    ]
    if foreign:
        return PlanItem(
            name=record["name"], file=record["rel_name"], action="conflict",
            reason=f"PG already has {len(foreign)} row(s) with the same title and no husk-md: tag "
                   f"(ids={[r['id'] for r in foreign]}) — not created by this tool, not touched",
            husk_tag=record["husk_tag"],
        )
    return PlanItem(
        name=record["name"], file=record["rel_name"], action="create",
        reason="no existing husk-md-tagged row and no title collision",
        husk_tag=record["husk_tag"],
    )


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_plan(memory_dir: Path, backend: PgBackend) -> dict[str, Any]:
    locals_, errors = discover_local_memories(memory_dir)
    errors = list(errors)
    items: list[PlanItem] = []
    counts = {"create": 0, "update": 0, "skip": 0, "conflict": 0, "error": 0}
    records_by_name: dict[str, dict[str, Any]] = {}
    for lm in locals_:
        try:
            record = build_record(lm)
        except FrontmatterError as exc:
            errors.append({"file": lm.rel_name, "error": str(exc)})
            continue
        records_by_name[record["name"]] = record
        item = plan_one(record, backend)
        items.append(item)
        counts[item.action] += 1
    # `error` counts BOTH plan_one()-detected anomalies (item.action == "error", already tallied above)
    # AND frontmatter parse failures (never became an `item` at all) — total them explicitly rather than
    # conflating the two loops.
    counts["error"] = counts["error"] + len(errors)
    return {
        "generated_at": _utcnow_iso(),
        "memory_dir": str(memory_dir),
        "total_local_files": len(locals_) + len(errors),
        "counts": counts,
        "items": [item.__dict__ for item in items],
        "errors": errors,
        "_records_by_name": records_by_name,  # internal: reused by apply(), stripped before printing
    }


def _plan_for_output(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def cmd_plan(args: argparse.Namespace) -> int:
    backend = LivePgBackend(Path(args.work_root))
    plan = build_plan(Path(args.memory_dir), backend)
    out = _plan_for_output(plan)
    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"[plan] wrote {args.out}", file=sys.stderr)
    return 0


def apply_plan(memory_dir: Path, backend: PgBackend) -> dict[str, Any]:
    """Re-derives the plan against the given (live or fake) backend and acts on it. This is the function
    both `cmd_apply` (production, LivePgBackend) and the PAT (FakePgBackend) call — one code path, not a
    PAT-side reimplementation that could silently drift from what production actually does."""
    plan = build_plan(memory_dir, backend)
    records_by_name = plan["_records_by_name"]
    results = []
    counts = {"created": 0, "updated": 0, "skipped": 0, "conflict": 0, "error": 0}
    for item in plan["items"]:
        item = dict(item)
        record = records_by_name.get(item["name"])
        try:
            if item["action"] == "create":
                backend.store(
                    memory_type=record["memory_type"], category=record["category"],
                    title=record["title"], tags_csv=record["tags_csv"],
                    importance=DEFAULT_IMPORTANCE, content=record["content"],
                    scope=DEFAULT_SCOPE, visibility=DEFAULT_VISIBILITY,
                )
                verify = backend.find_by_tag(record["husk_tag"])
                if len(verify) != 1:
                    raise SyncError(
                        f"post-create verify failed: found {len(verify)} row(s) for tag "
                        f"{record['husk_tag']!r} (expected exactly 1)"
                    )
                item["status"] = "created"
                item["id"] = verify[0]["id"]
                counts["created"] += 1
            elif item["action"] == "update":
                backend.update(
                    item["existing_id"], title=record["title"], category=record["category"],
                    memory_type=record["memory_type"], content=record["content"],
                    tags_csv=record["tags_csv"], importance=DEFAULT_IMPORTANCE,
                )
                item["status"] = "updated"
                item["id"] = item["existing_id"]
                counts["updated"] += 1
            elif item["action"] == "skip":
                item["status"] = "skipped"
                item["id"] = item["existing_id"]
                counts["skipped"] += 1
            elif item["action"] == "conflict":
                item["status"] = "conflict-skipped"
                item["id"] = None
                counts["conflict"] += 1
            else:
                item["status"] = "error"
                item["id"] = None
                counts["error"] += 1
        except SyncError as exc:
            item["status"] = "error"
            item["id"] = None
            item["error"] = str(exc)
            counts["error"] += 1
        results.append(item)

    return {
        "generated_at": _utcnow_iso(),
        "memory_dir": str(memory_dir),
        "counts": counts,
        "parse_errors": plan["errors"],
        "results": results,
    }


def cmd_apply(args: argparse.Namespace) -> int:
    if not args.yes:
        print("apply requires --yes (this writes to production PG)", file=sys.stderr)
        return 2
    backend = LivePgBackend(Path(args.work_root))
    report = apply_plan(Path(args.memory_dir), backend)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"[apply] wrote {args.out}", file=sys.stderr)
    return 0 if report["counts"]["error"] == 0 else 1


def compute_status(memory_dir: Path, backend: PgBackend) -> dict[str, Any]:
    locals_, errors = discover_local_memories(memory_dir)
    synced = 0
    behind = 0
    missing = 0
    ambiguous = 0
    last_sync: Optional[str] = None
    for lm in locals_:
        try:
            record = build_record(lm)
        except FrontmatterError:
            continue
        rows = backend.find_by_tag(record["husk_tag"])
        if len(rows) > 1:
            ambiguous += 1
            continue
        if not rows:
            missing += 1
            continue
        row = rows[0]
        if row.get("updated_at") and (last_sync is None or row["updated_at"] > last_sync):
            last_sync = row["updated_at"]
        if _row_matches_record(row, record):
            synced += 1
        else:
            behind += 1
    return {
        "generated_at": _utcnow_iso(),
        "memory_dir": str(memory_dir),
        "total_local_files": len(locals_) + len(errors),
        "parse_errors": len(errors),
        "synced": synced,
        "behind": behind,
        "missing": missing,
        "ambiguous": ambiguous,
        "last_sync_at": last_sync,
    }


def cmd_status(args: argparse.Namespace) -> int:
    backend = LivePgBackend(Path(args.work_root))
    report = compute_status(Path(args.memory_dir), backend)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--memory-dir", default=str(DEFAULT_MEMORY_DIR))
    parser.add_argument("--work-root", default=str(WORK_ROOT))
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="read-only classification report; writes nothing")
    p_plan.add_argument("--out", default=None, help="also write the JSON report to this path")
    p_plan.set_defaults(func=cmd_plan)

    p_apply = sub.add_parser("apply", help="create/update PG rows per the current plan")
    p_apply.add_argument("--yes", action="store_true", default=False)
    p_apply.add_argument("--out", default=None)
    p_apply.set_defaults(func=cmd_apply)

    p_status = sub.add_parser("status", help="sync/behind/missing counts + last sync time")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
