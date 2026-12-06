from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from modules.registry_support import atomic_write_yaml, load_yaml_mapping, utc_now_iso


def knowledge_registry_dir(root: Path) -> Path:
    return root / "registry" / "knowledge"


def common_sense_path(root: Path) -> Path:
    return knowledge_registry_dir(root) / "common_sense.yaml"


def terminology_path(root: Path) -> Path:
    return knowledge_registry_dir(root) / "terminology.yaml"


def _slug(value: str) -> str:
    lowered = value.strip().lower()
    lowered = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", lowered)
    lowered = lowered.strip("-")
    return lowered or "entry"


def _load_common_sense(root: Path) -> dict[str, Any]:
    return load_yaml_mapping(
        common_sense_path(root),
        default={"schema_version": 1, "entries": []},
    )


def _load_terminology(root: Path) -> dict[str, Any]:
    return load_yaml_mapping(
        terminology_path(root),
        default={"schema_version": 1, "terms": []},
    )


def _common_sense_entries(root: Path) -> list[dict[str, Any]]:
    rows = _load_common_sense(root).get("entries")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _term_entries(root: Path) -> list[dict[str, Any]]:
    rows = _load_terminology(root).get("terms")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def list_knowledge(root: Path) -> dict[str, Any]:
    common = _common_sense_entries(root)
    terms = _term_entries(root)
    return {
        "status": "ok",
        "action": "list",
        "bundle": "B-bhcns-common-sense-terminology-v1",
        "state": "BH_KNOWLEDGE_CLEAR",
        "common_sense_file": str(common_sense_path(root)),
        "terminology_file": str(terminology_path(root)),
        "common_sense_count": len(common),
        "term_count": len(terms),
        "common_sense": common,
        "terms": terms,
    }


def verify_knowledge(root: Path) -> dict[str, Any]:
    common = _common_sense_entries(root)
    terms = _term_entries(root)
    findings: list[dict[str, Any]] = []
    if not common:
        findings.append(
            {
                "severity": "block",
                "summary": "common sense registry has no entries",
                "target": str(common_sense_path(root)),
            }
        )
    if not terms:
        findings.append(
            {
                "severity": "block",
                "summary": "terminology registry has no terms",
                "target": str(terminology_path(root)),
            }
        )

    common_ids: set[str] = set()
    for row in common:
        missing = [field for field in ("id", "title", "content", "owner", "status") if not row.get(field)]
        row_id = str(row.get("id") or "")
        if missing:
            findings.append({"severity": "block", "id": row_id, "summary": "common sense entry missing fields", "missing": missing})
        if row_id in common_ids:
            findings.append({"severity": "block", "id": row_id, "summary": "duplicate common sense id"})
        common_ids.add(row_id)

    term_keys: set[str] = set()
    canonical_terms: set[str] = set()
    for row in terms:
        missing = [field for field in ("key", "term", "definition", "owner", "status") if not row.get(field)]
        key = str(row.get("key") or "")
        term = str(row.get("term") or "")
        if missing:
            findings.append({"severity": "block", "key": key, "summary": "terminology entry missing fields", "missing": missing})
        if key in term_keys:
            findings.append({"severity": "block", "key": key, "summary": "duplicate terminology key"})
        if term in canonical_terms:
            findings.append({"severity": "block", "term": term, "summary": "duplicate canonical term"})
        term_keys.add(key)
        canonical_terms.add(term)

    return {
        "status": "ok" if not findings else "error",
        "action": "verify",
        "bundle": "B-bhcns-common-sense-terminology-v1",
        "state": "BH_KNOWLEDGE_CLEAR" if not findings else "BH_KNOWLEDGE_PAIN",
        "common_sense_count": len(common),
        "term_count": len(terms),
        "finding_count": len(findings),
        "findings": findings,
        "common_sense_file": str(common_sense_path(root)),
        "terminology_file": str(terminology_path(root)),
    }


def upsert_common_sense(
    root: Path,
    *,
    entry_id: str | None,
    title: str,
    content: str,
    owner: str,
    source: str,
    scope: str,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    loaded = _load_common_sense(root)
    rows = _common_sense_entries(root)
    row_id = entry_id or _slug(title)
    next_row = {
        "id": row_id,
        "title": title,
        "content": content,
        "owner": owner,
        "scope": scope,
        "status": "active",
        "source": source,
        "tags": tags or [],
        "created_or_updated_at": utc_now_iso(),
    }
    loaded["entries"] = [row for row in rows if row.get("id") != row_id] + [next_row]
    loaded["updated_at"] = utc_now_iso()
    atomic_write_yaml(common_sense_path(root), loaded)
    return {
        "status": "ok",
        "action": "add-common-sense",
        "state": "BH_KNOWLEDGE_CLEAR",
        "entry": next_row,
        "common_sense_file": str(common_sense_path(root)),
    }


def upsert_term(
    root: Path,
    *,
    key: str | None,
    term: str,
    definition: str,
    owner: str,
    source: str,
    aliases: list[str] | None = None,
    canonical_usage: str | None = None,
) -> dict[str, Any]:
    loaded = _load_terminology(root)
    rows = _term_entries(root)
    row_key = key or _slug(term)
    next_row = {
        "key": row_key,
        "term": term,
        "definition": definition,
        "aliases": aliases or [],
        "canonical_usage": canonical_usage or term,
        "owner": owner,
        "status": "active",
        "source": source,
        "created_or_updated_at": utc_now_iso(),
    }
    loaded["terms"] = [row for row in rows if row.get("key") != row_key and row.get("term") != term] + [next_row]
    loaded["updated_at"] = utc_now_iso()
    atomic_write_yaml(terminology_path(root), loaded)
    return {
        "status": "ok",
        "action": "add-term",
        "state": "BH_KNOWLEDGE_CLEAR",
        "term": next_row,
        "terminology_file": str(terminology_path(root)),
    }


def lookup_knowledge(root: Path, *, query: str, limit: int = 10) -> dict[str, Any]:
    needle = query.casefold()
    hits: list[dict[str, Any]] = []
    for row in _common_sense_entries(root):
        haystack = " ".join(str(row.get(field) or "") for field in ("id", "title", "content", "owner", "scope", "source")).casefold()
        if needle in haystack:
            hits.append({"kind": "common_sense", "id": row.get("id"), "title": row.get("title"), "content": row.get("content")})
    for row in _term_entries(root):
        aliases = row.get("aliases") if isinstance(row.get("aliases"), list) else []
        haystack = " ".join(
            [str(row.get(field) or "") for field in ("key", "term", "definition", "canonical_usage", "owner", "source")]
            + [str(alias) for alias in aliases]
        ).casefold()
        if needle in haystack:
            hits.append({"kind": "term", "key": row.get("key"), "term": row.get("term"), "definition": row.get("definition")})
    return {
        "status": "ok",
        "action": "lookup",
        "bundle": "B-bhcns-common-sense-terminology-v1",
        "state": "BH_KNOWLEDGE_CLEAR",
        "query": query,
        "hit_count": len(hits[:limit]),
        "hits": hits[:limit],
    }
