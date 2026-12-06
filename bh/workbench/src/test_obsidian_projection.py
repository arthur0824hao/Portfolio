"""Tests for the read-only Workbench Obsidian projection helper."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

from obsidian_projection import ProjectionAccessError, list_notes, read_note


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "Work"
    vault = tmp_path / "Project" / "Obsidian" / "Work"
    (source / "note").mkdir(parents=True)
    (vault / "note").mkdir(parents=True)
    return source, vault


def test_read_note_returns_fresh_when_projection_matches(tmp_path: Path) -> None:
    source, vault = _roots(tmp_path)
    (source / "note" / "sample.md").write_text("# source\n", encoding="utf-8")
    (vault / "note" / "sample.md").write_text("# source\n", encoding="utf-8")
    note = read_note(vault, source, "note/sample.md")
    assert note["freshness"] == "fresh"
    assert note["content"] == "# source\n"


def test_read_note_marks_diverged_projection_stale(tmp_path: Path) -> None:
    source, vault = _roots(tmp_path)
    (source / "note" / "sample.md").write_text("# source new\n", encoding="utf-8")
    (vault / "note" / "sample.md").write_text("# source old\n", encoding="utf-8")
    assert read_note(vault, source, "note/sample.md")["freshness"] == "stale"


def test_read_note_rejects_traversal(tmp_path: Path) -> None:
    source, vault = _roots(tmp_path)
    with pytest.raises(ProjectionAccessError, match="outside projection root"):
        read_note(vault, source, "../private.md")


def test_list_notes_exposes_only_allowlisted_text_files(tmp_path: Path) -> None:
    source, vault = _roots(tmp_path)
    (source / "note" / "sample.md").write_text("ok", encoding="utf-8")
    (vault / "note" / "sample.md").write_text("ok", encoding="utf-8")
    (vault / "note" / "binary.pdf").write_bytes(b"not exposed")
    assert list_notes(vault, source) == [{"path": "note/sample.md", "freshness": "fresh"}]
