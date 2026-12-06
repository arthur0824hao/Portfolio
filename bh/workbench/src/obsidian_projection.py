"""Path-safe, read-only access to the canonical Obsidian Work projection."""

from __future__ import annotations

import hashlib
from pathlib import Path


TEXT_SUFFIXES = frozenset({".md", ".txt", ".json", ".yaml", ".yml"})
MAX_NOTE_BYTES = 1_000_000


class ProjectionAccessError(ValueError):
    """Raised when a caller requests a path outside the public projection."""


def _contained_path(root: Path, relative_path: str) -> Path:
    root = root.resolve()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ProjectionAccessError("path outside projection root") from exc
    return candidate


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise ProjectionAccessError("projected note not found")
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise ProjectionAccessError("projected note suffix is not allowlisted")
    if path.stat().st_size > MAX_NOTE_BYTES:
        raise ProjectionAccessError("projected note exceeds read limit")
    return path.read_text(encoding="utf-8")


def _freshness(projected: Path, source: Path) -> str:
    if not source.is_file():
        return "blocked"
    if projected.read_bytes() == source.read_bytes():
        return "fresh"
    return "stale"


def read_note(vault_root: Path, source_root: Path, relative_path: str) -> dict[str, str]:
    projected = _contained_path(vault_root, relative_path)
    source = _contained_path(source_root, relative_path)
    content = _read_text(projected)
    return {
        "path": projected.relative_to(vault_root.resolve()).as_posix(),
        "content": content,
        "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "freshness": _freshness(projected, source),
    }


def list_notes(vault_root: Path, source_root: Path, *, limit: int = 200) -> list[dict[str, str]]:
    root = vault_root.resolve()
    notes: list[dict[str, str]] = []
    for candidate in sorted(root.rglob("*")):
        if len(notes) >= limit or not candidate.is_file() or candidate.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            projected = _contained_path(root, candidate.relative_to(root).as_posix())
            source = _contained_path(source_root, projected.relative_to(root).as_posix())
            notes.append({
                "path": projected.relative_to(root).as_posix(),
                "freshness": _freshness(projected, source),
            })
        except ProjectionAccessError:
            continue
    return notes
