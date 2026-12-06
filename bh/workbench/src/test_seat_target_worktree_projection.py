"""Focused contract tests for the Workbench Target/Work same-generation read model."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import seat_target_worktree_projection as projection  # noqa: E402


def _row(
    row_id: str,
    *,
    parent: str = "",
    status: str = "active",
    owner: str = "owner-a",
    writer: str = "writer-a",
    agent: str = "agent-a",
    depends_on: str = "",
) -> dict[str, str]:
    row = {field: "" for field in projection.WPT_FIELDS}
    row.update({
        "id": row_id,
        "parent": parent,
        "label": f"label:{row_id}",
        "stage": "fixture",
        "current": "0",
        "total": "1",
        "status": status,
        "owner": owner,
        "writer": writer,
        "agent": agent,
        "depends_on": depends_on,
    })
    return row


def _fixture_snapshot() -> projection.BoardSnapshot:
    return projection.snapshot_from_rows([
        _row("Target.Root", agent=""),
        _row("Target.Root.Assigned", parent="Target.Root", agent="Agent-A"),
        _row(
            "Target.Root.WriterOnly",
            parent="Target.Root",
            owner="Agent-B",
            writer="Agent-A",
            agent="Agent-B",
        ),
        _row(
            "Target.Root.Unassigned",
            parent="Target.Root",
            owner="Agent-A",
            writer="Agent-A",
            agent="",
        ),
        _row("Other.Root.Dependency", depends_on="", agent="Agent-B"),
        _row(
            "Other.Root.Dependent",
            parent="Other.Root.Dependency",
            agent="Agent-B",
            depends_on="Target.Root.Assigned",
        ),
    ])


def test_target_and_agent_worktree_share_one_generation_but_keep_distinct_identity() -> None:
    snapshot = _fixture_snapshot()

    result = projection.build_read_model(
        snapshot,
        target_root_id="Target.Root",
        agent="agent-a",
        target_leaf_id="Target.Root.Assigned",
    )

    assert result["ok"] is True
    assert result["stale"] is False
    assert result["generation"]["value"] == snapshot.generation
    assert result["target_tree"]["row_ids"] == [
        "Target.Root",
        "Target.Root.Assigned",
        "Target.Root.Unassigned",
        "Target.Root.WriterOnly",
    ]
    assert result["target_tree"]["leaf_ids"] == [
        "Target.Root.Assigned",
        "Target.Root.Unassigned",
        "Target.Root.WriterOnly",
    ]
    assert result["work_tree"]["row_ids"] == ["Target.Root.Assigned"]
    assert result["work_tree"]["leaf_ids"] == ["Target.Root.Assigned"]
    assert result["target_tree"]["nodes"][1]["row_generation"] == snapshot.row_generations["Target.Root.Assigned"]
    assert result["work_tree"]["nodes"][0]["board_generation"] == snapshot.generation
    assert result["target_tree"]["focus_leaf_id"] == "Target.Root.Assigned"
    assert result["work_tree"]["focus_leaf_id"] == "Target.Root.Assigned"

    assigned = result["target_tree"]["nodes"][1]
    assert assigned["identity"]["source"] == "wpt.row.id"
    assert assigned["worktree"] == {
        "state": "assigned",
        "key": "agent:agent-a",
        "agent": "agent-a",
        "source_field": "row.agent",
        "source_row_id": "Target.Root.Assigned",
        "fail_closed": False,
    }

    sources = result["authoritative_sources"]
    assert sources["target_root"]["hierarchy"] == "wpt.row.parent"
    assert sources["target_root"]["leaf"] == "absence of parent children; depends_on is not ancestry"
    assert sources["worktree"]["source"] == "wpt.row.agent"
    assert sources["worktree"]["owner_is_membership"] is False
    assert sources["worktree"]["writer_is_membership"] is False


def test_target_tree_does_not_pull_dependency_only_rows_into_parent_subtree() -> None:
    result = projection.build_read_model(
        _fixture_snapshot(),
        target_root_id="Target.Root",
        agent="agent-b",
    )

    assert result["ok"] is True
    assert "Other.Root.Dependency" not in result["target_tree"]["row_ids"]
    assert "Other.Root.Dependent" not in result["target_tree"]["row_ids"]
    # Work Tree is agent-wide, so Agent-B's rows under another target remain
    # visible. Only the explicit target/work intersection is scoped.
    assert result["work_tree"]["row_ids"] == [
        "Other.Root.Dependency",
        "Other.Root.Dependent",
        "Target.Root.WriterOnly",
    ]
    assert result["work_tree"]["target_scoped_row_ids"] == ["Target.Root.WriterOnly"]
    assert result["work_tree"]["target_scoped_leaf_ids"] == ["Target.Root.WriterOnly"]
    assert result["work_tree"]["scope"] == "agent-wide"
    other = next(
        node for node in result["work_tree"]["nodes"] if node["id"] == "Other.Root.Dependent"
    )
    assert other["target_root_id"] == "Other.Root.Dependency"


def test_owner_or_writer_without_agent_is_explicitly_unassigned() -> None:
    result = projection.build_read_model(
        _fixture_snapshot(),
        target_root_id="Target.Root",
        agent="agent-a",
    )
    unassigned = next(
        node for node in result["target_tree"]["nodes"] if node["id"] == "Target.Root.Unassigned"
    )

    assert unassigned["row"]["owner"] == "Agent-A"
    assert unassigned["row"]["writer"] == "Agent-A"
    assert unassigned["worktree"]["state"] == "unassigned"
    assert unassigned["worktree"]["key"] is None
    assert unassigned["worktree"]["fail_closed"] is True
    assert "Target.Root.Unassigned" not in result["work_tree"]["row_ids"]


def test_missing_root_and_unknown_worktree_fail_closed_without_global_fallback() -> None:
    snapshot = _fixture_snapshot()

    missing_root = projection.build_read_model(
        snapshot,
        target_root_id="Target.DoesNotExist",
        agent="agent-a",
    )
    assert missing_root["ok"] is False
    assert missing_root["error"] == "stale_target_root"
    assert missing_root["target_tree"]["nodes"] == []
    assert missing_root["work_tree"]["nodes"] == []

    unknown_agent = projection.build_read_model(
        snapshot,
        target_root_id="Target.Root",
        agent="agent-never-seen",
    )
    assert unknown_agent["ok"] is False
    assert unknown_agent["error"] == "unknown_worktree"
    assert unknown_agent["work_tree"]["state"] == "unknown"
    assert unknown_agent["work_tree"]["nodes"] == []
    assert unknown_agent["work_tree"]["identity"]["fail_closed"] is True


def test_cross_generation_join_is_refused_and_both_planes_are_empty() -> None:
    first = _fixture_snapshot()
    second = projection.snapshot_from_rows([
        _row("Target.Root"),
        _row("Target.Root.Assigned", parent="Target.Root", agent="Agent-A", status="blocked"),
    ])
    assert first.generation != second.generation

    result = projection.build_same_generation_read_model(
        first,
        second,
        target_root_id="Target.Root",
        agent="agent-a",
    )

    assert result["ok"] is False
    assert result["error"] == "cross_generation"
    assert result["stale"] is True
    assert result["generation"]["same"] is False
    assert result["target_tree"]["state"] == "stale-generation"
    assert result["work_tree"]["state"] == "stale-generation"
    assert result["target_tree"]["nodes"] == []
    assert result["work_tree"]["nodes"] == []


def test_expected_generation_mismatch_is_fail_closed() -> None:
    snapshot = _fixture_snapshot()
    result = projection.build_read_model(
        snapshot,
        target_root_id="Target.Root",
        agent="agent-a",
        expected_generation="board-sha256:stale-fixture-generation",
    )

    assert result["ok"] is False
    assert result["error"] == "stale_generation"
    assert result["stale"] is True
    assert result["generation"]["expected"] == "board-sha256:stale-fixture-generation"
    assert result["target_tree"]["nodes"] == []
    assert result["work_tree"]["nodes"] == []


def test_disk_generation_check_detects_a_changed_board(tmp_path: Path) -> None:
    board = tmp_path / "wpt-registry.tsv"
    header = "# " + "\t".join(projection.WPT_FIELDS)

    def write(rows: list[dict[str, str]]) -> None:
        lines = [header]
        lines.extend("\t".join(row.get(field, "") for field in projection.WPT_FIELDS) for row in rows)
        board.write_text("\n".join(lines) + "\n", encoding="utf-8")

    rows = [_row("Target.Root"), _row("Target.Root.Leaf", parent="Target.Root")]
    write(rows)
    snapshot = projection.read_board_snapshot(board)
    assert projection.check_snapshot_current(snapshot)["ok"] is True

    rows[1]["status"] = "blocked"
    write(rows)
    current = projection.check_snapshot_current(snapshot)
    assert current["ok"] is False
    assert current["stale"] is True
    assert current["error"] == "stale_generation"
    assert current["expected_generation"] == snapshot.generation
    assert current["current_generation"] != snapshot.generation


def test_duplicate_row_identity_refuses_snapshot() -> None:
    with pytest.raises(projection.ReadContractError) as error:
        projection.snapshot_from_rows([_row("Duplicate"), _row("Duplicate")])
    assert error.value.code == "duplicate_row_id"
