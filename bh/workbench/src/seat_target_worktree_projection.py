"""Same-generation read contract for the Workbench Target and Work trees.

The Workbench has two deliberately different read planes:

* Target Tree is the WPT hierarchy.  Its root and ancestry come from an
  explicit WPT id and the row ``parent`` field.
* Agent Work Tree is an assignment view.  Membership comes only from the
  row ``agent`` field.  ``owner`` and ``writer`` remain useful row metadata,
  but neither can manufacture an assignment or a worktree identity.

Both planes must be derived from one immutable board snapshot.  The board
generation is the SHA-256 of the exact canonical registry bytes; every row
also carries the writer-compatible row generation.  This module is a
read-only contract: it does not write a cache, WPT row, UI state, WAG state,
or worktree state.

The public ``build_same_generation_read_model`` function accepts two
snapshots so a future backend can keep the Target and Work readers separate
without allowing a cross-generation join.  ``read_same_generation_model`` is
the safe convenience path for a single board read.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping


_WORK_ROOT = Path(__file__).resolve().parents[4]
# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[2])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402
_wpt_row_generation = bh_body.body_module("wpt_core").row_generation
WPT_FIELDS = bh_body.body_module("wpt_reader").WPT_FIELDS
read_wpt_rows = bh_body.body_module("wpt_reader").read_wpt_rows
resolve_wpt_registry = bh_body.body_module("wpt_registry_path").resolve_wpt_registry


CONTRACT_ID = "Shrike.Workbench.SeatTargetWorktreeSameGenerationContract.20260806"
SCHEMA_VERSION = "workbench-seat-target-worktree-same-generation/v1"
BOARD_GENERATION_PREFIX = "board-sha256:"
WORKTREE_KEY_PREFIX = "agent:"

TERMINAL_STATUSES = frozenset({
    "done",
    "completed",
    "superseded",
    "moot",
    "archived",
    "cancelled",
    "closed",
})


class ReadContractError(RuntimeError):
    """A board snapshot cannot be used as an authoritative read source."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class BoardSnapshot:
    """Immutable-in-use view of one canonical WPT byte snapshot."""

    path: Path
    board_sha256: str
    generation: str
    rows: tuple[dict[str, str], ...]
    source_kind: str = "wpt-registry"

    @property
    def rows_by_id(self) -> dict[str, dict[str, str]]:
        return {str(row.get("id") or ""): dict(row) for row in self.rows}

    @property
    def row_generations(self) -> dict[str, str]:
        return {
            str(row.get("id") or ""): _wpt_row_generation(row)
            for row in self.rows
            if str(row.get("id") or "").strip()
        }

    def metadata(self) -> dict[str, Any]:
        return {
            "kind": self.source_kind,
            "path": str(self.path),
            "board_sha256": self.board_sha256,
            "generation": self.generation,
            "row_count": len(self.rows),
        }


def _default_work_root() -> Path:
    return Path(os.environ.get("WORK_ROOT") or _WORK_ROOT).resolve()


def _canonical_path(board_path: Path | str | None) -> Path:
    if board_path is None:
        # The resolver is authoritative and deliberately raises on a split
        # brain; silently falling back to the legacy name would create a
        # different generation and make the two planes unsafe to join.
        return resolve_wpt_registry(_default_work_root()).resolve()
    return Path(board_path).resolve()


def _board_generation(raw: bytes) -> tuple[str, str]:
    digest = hashlib.sha256(raw).hexdigest()
    return digest, f"{BOARD_GENERATION_PREFIX}{digest}"


def _validate_rows(rows: Iterable[Mapping[str, Any]], path: Path) -> tuple[dict[str, str], ...]:
    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in rows:
        row = {field: str(raw.get(field, "") or "") for field in WPT_FIELDS}
        row_id = row["id"].strip()
        if not row_id:
            continue
        if row_id in seen:
            raise ReadContractError(
                "duplicate_row_id",
                f"canonical WPT registry contains duplicate id {row_id!r}: {path}",
            )
        seen.add(row_id)
        row["id"] = row_id
        normalized.append(row)
    return tuple(normalized)


def read_board_snapshot(board_path: Path | str | None = None) -> BoardSnapshot:
    """Read one canonical board snapshot and bind its bytes to a generation.

    ``read_wpt_rows`` remains the row parser of record.  The surrounding byte
    reads prove that the row parse did not race an atomic board replacement;
    if bytes differ during the read, callers get a typed refusal instead of a
    mixed target/work projection.
    """

    path = _canonical_path(board_path)
    try:
        first = path.read_bytes()
    except OSError as exc:
        raise ReadContractError("board_unreadable", f"cannot read canonical WPT registry {path}: {exc}") from exc

    try:
        rows = read_wpt_rows(path)
        second = path.read_bytes()
    except OSError as exc:
        raise ReadContractError("board_unreadable", f"cannot complete WPT registry read {path}: {exc}") from exc
    if first != second:
        raise ReadContractError(
            "stale_generation",
            f"WPT registry changed while it was being read: {path}",
        )

    board_sha256, generation = _board_generation(first)
    return BoardSnapshot(
        path=path,
        board_sha256=board_sha256,
        generation=generation,
        rows=_validate_rows(rows, path),
    )


def snapshot_from_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    generation: str | None = None,
    source_path: Path | str = "<fixture>/wpt-registry.tsv",
) -> BoardSnapshot:
    """Build a deterministic in-memory fixture snapshot.

    Production callers should use :func:`read_board_snapshot`.  This helper
    exists so focused tests can exercise both planes without touching the live
    registry or creating a second source of truth.
    """

    path = Path(source_path).resolve() if str(source_path) != "<fixture>/wpt-registry.tsv" else Path(source_path)
    normalized = _validate_rows(rows, path)
    serialized = "\n".join(
        "\t".join(str(row.get(field, "")) for field in WPT_FIELDS)
        for row in normalized
    ).encode("utf-8")
    board_sha256, derived_generation = _board_generation(serialized)
    return BoardSnapshot(
        path=path,
        board_sha256=board_sha256,
        generation=str(generation or f"fixture-{derived_generation}"),
        rows=normalized,
        source_kind="fixture",
    )


def check_snapshot_current(
    snapshot: BoardSnapshot,
    board_path: Path | str | None = None,
) -> dict[str, Any]:
    """Re-read only the source bytes and report whether a snapshot is stale."""

    path = _canonical_path(board_path) if board_path is not None else snapshot.path
    try:
        current = path.read_bytes()
    except OSError as exc:
        return {
            "ok": False,
            "stale": True,
            "error": "board_unreadable",
            "detail": str(exc),
            "expected_generation": snapshot.generation,
            "current_generation": None,
            "path": str(path),
        }
    current_sha, current_generation = _board_generation(current)
    return {
        "ok": current_generation == snapshot.generation,
        "stale": current_generation != snapshot.generation,
        "error": None if current_generation == snapshot.generation else "stale_generation",
        "expected_generation": snapshot.generation,
        "current_generation": current_generation,
        "expected_sha256": snapshot.board_sha256,
        "current_sha256": current_sha,
        "path": str(path),
    }


def _clean_id(value: Any) -> str:
    return str(value or "").strip()


def _agent_identity(value: Any) -> str:
    """Normalize seat spelling, but never substitute another row field."""

    return _clean_id(value).casefold()


def _worktree_key(agent: str) -> str | None:
    return f"{WORKTREE_KEY_PREFIX}{agent}" if agent else None


def _dependencies(row: Mapping[str, Any]) -> list[str]:
    raw = _clean_id(row.get("depends_on"))
    if not raw:
        return []
    values: set[str] = set()
    for item in raw.replace(";", ",").replace("|", ",").split(","):
        value = item.strip()
        if value:
            values.add(value)
    return sorted(values)


def _children(rows_by_id: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    result = {row_id: [] for row_id in rows_by_id}
    for row_id, row in rows_by_id.items():
        parent = _clean_id(row.get("parent"))
        if parent in result:
            result[parent].append(row_id)
    for child_ids in result.values():
        child_ids.sort()
    return result


def _parent_cycle_for(row_id: str, rows_by_id: Mapping[str, Mapping[str, Any]]) -> list[str] | None:
    path: list[str] = []
    positions: dict[str, int] = {}
    current = row_id
    while current and current in rows_by_id:
        if current in positions:
            return path[positions[current]:] + [current]
        positions[current] = len(path)
        path.append(current)
        current = _clean_id(rows_by_id[current].get("parent"))
    return None


def _target_ids(
    root_id: str,
    rows_by_id: Mapping[str, Mapping[str, Any]],
    children: Mapping[str, list[str]],
) -> tuple[list[str], list[str]]:
    selected: list[str] = []
    queue = [root_id]
    seen: set[str] = set()
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        selected.append(current)
        queue.extend(children.get(current, []))
    cycles = [cycle for cycle in (_parent_cycle_for(row_id, rows_by_id) for row_id in selected) if cycle]
    # Stable de-duplication keeps the error payload deterministic.
    unique_cycles: list[str] = []
    cycle_keys: set[tuple[str, ...]] = set()
    for cycle in cycles:
        key = tuple(cycle)
        if key not in cycle_keys:
            cycle_keys.add(key)
            unique_cycles.append(" -> ".join(cycle))
    return selected, unique_cycles


def _ancestry(row_id: str, rows_by_id: Mapping[str, Mapping[str, Any]]) -> list[str]:
    chain: list[str] = []
    current = row_id
    seen: set[str] = set()
    while current and current in rows_by_id and current not in seen:
        seen.add(current)
        chain.append(current)
        current = _clean_id(rows_by_id[current].get("parent"))
    return list(reversed(chain))


def _hierarchy_root(row_id: str, rows_by_id: Mapping[str, Mapping[str, Any]]) -> str:
    """Return the observed top row for a work-tree row, without guessing a parent."""

    chain = _ancestry(row_id, rows_by_id)
    return chain[0] if chain else row_id


def _row_payload(
    row: Mapping[str, Any],
    *,
    snapshot: BoardSnapshot,
    plane: str,
    target_root_id: str | None,
    is_leaf: bool,
    ancestry: list[str],
) -> dict[str, Any]:
    row_id = _clean_id(row.get("id"))
    agent = _agent_identity(row.get("agent"))
    assigned = bool(agent)
    worktree = {
        "state": "assigned" if assigned else "unassigned",
        "key": _worktree_key(agent),
        "agent": agent or None,
        "source_field": "row.agent",
        "source_row_id": row_id,
        "fail_closed": not assigned,
    }
    public_row = {field: _clean_id(row.get(field)) for field in WPT_FIELDS}
    return {
        "id": row_id,
        "row": public_row,
        "row_generation": snapshot.row_generations[row_id],
        "board_generation": snapshot.generation,
        "plane": plane,
        "target_root_id": target_root_id,
        "parent": _clean_id(row.get("parent")),
        "ancestry": ancestry,
        "is_leaf": is_leaf,
        "dependencies": _dependencies(row),
        "identity": {
            "id": row_id,
            "source": "wpt.row.id",
            "target_hierarchy_source": "wpt.row.parent",
            "worktree_membership_source": "wpt.row.agent",
        },
        "worktree": worktree,
    }


def _empty_plane(state: str, *, error: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "state": state,
        "root_id": None,
        "row_ids": [],
        "leaf_ids": [],
        "nodes": [],
    }
    if error:
        payload["error"] = error
    return payload


def _stale_model(
    *,
    target_snapshot: BoardSnapshot,
    work_snapshot: BoardSnapshot,
    error: str,
    expected_generation: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "schema": SCHEMA_VERSION,
        "contract_id": CONTRACT_ID,
        "stale": True,
        "error": error,
        "generation": {
            "expected": expected_generation,
            "target": target_snapshot.generation,
            "work": work_snapshot.generation,
            "same": target_snapshot.generation == work_snapshot.generation,
        },
        "authoritative_sources": {
            "target": target_snapshot.metadata(),
            "work": work_snapshot.metadata(),
        },
        "target_tree": _empty_plane("stale-generation", error=error),
        "work_tree": _empty_plane("stale-generation", error=error),
    }
    if detail:
        payload["detail"] = detail
    return payload


def _base_model(snapshot: BoardSnapshot) -> dict[str, Any]:
    return {
        "ok": True,
        "schema": SCHEMA_VERSION,
        "contract_id": CONTRACT_ID,
        "stale": False,
        "generation": {
            "value": snapshot.generation,
            "board_sha256": snapshot.board_sha256,
            "same": True,
        },
        "authoritative_sources": {
            "board": {
                **snapshot.metadata(),
                "authority": "canonical WPT registry bytes",
            },
            "target_root": {
                "source": "request.target_root_id + wpt.row.id",
                "hierarchy": "wpt.row.parent",
                "leaf": "absence of parent children; depends_on is not ancestry",
            },
            "worktree": {
                "source": "wpt.row.agent",
                "membership": "exact normalized row.agent only",
                "key": "agent:<normalized row.agent>",
                "owner_is_membership": False,
                "writer_is_membership": False,
            },
        },
        "identity_rules": {
            "target_id": "exact wpt.row.id",
            "root_id": "explicit request; never inferred from agent/owner/writer",
            "leaf_id": "exact target-tree row id",
            "worktree_id": "agent:<casefold(trim(row.agent))>",
        },
    }


def build_same_generation_read_model(
    target_snapshot: BoardSnapshot,
    work_snapshot: BoardSnapshot,
    *,
    target_root_id: str | None,
    agent: str | None = None,
    expected_generation: str | None = None,
    target_leaf_id: str | None = None,
) -> dict[str, Any]:
    """Build Target and Work projections only when their generations agree."""

    expected = None if expected_generation is None else str(expected_generation).strip()
    if target_snapshot.generation != work_snapshot.generation:
        return _stale_model(
            target_snapshot=target_snapshot,
            work_snapshot=work_snapshot,
            error="cross_generation",
            expected_generation=expected,
            detail="Target Tree and agent Work Tree were read from different board generations",
        )
    if expected is not None and expected != target_snapshot.generation:
        return _stale_model(
            target_snapshot=target_snapshot,
            work_snapshot=work_snapshot,
            error="stale_generation",
            expected_generation=expected,
            detail="requested generation does not match the board snapshot",
        )

    root_id = _clean_id(target_root_id)
    if not root_id:
        return _stale_model(
            target_snapshot=target_snapshot,
            work_snapshot=work_snapshot,
            error="target_root_required",
            expected_generation=expected,
            detail="Target Tree requires an explicit root id; no agent-based fallback is allowed",
        )

    rows_by_id = target_snapshot.rows_by_id
    root_row = rows_by_id.get(root_id)
    if root_row is None:
        return _stale_model(
            target_snapshot=target_snapshot,
            work_snapshot=work_snapshot,
            error="stale_target_root",
            expected_generation=expected,
            detail=f"target root is absent from this board generation: {root_id}",
        )

    children = _children(rows_by_id)
    selected_ids, cycles = _target_ids(root_id, rows_by_id, children)
    if cycles:
        return _stale_model(
            target_snapshot=target_snapshot,
            work_snapshot=work_snapshot,
            error="target_cycle",
            expected_generation=expected,
            detail="; ".join(cycles),
        )

    selected = set(selected_ids)
    target_leaves = [row_id for row_id in selected_ids if not (set(children.get(row_id, [])) & selected)]
    target_nodes = [
        _row_payload(
            rows_by_id[row_id],
            snapshot=target_snapshot,
            plane="target-tree",
            target_root_id=root_id,
            is_leaf=row_id in target_leaves,
            ancestry=_ancestry(row_id, rows_by_id),
        )
        for row_id in selected_ids
    ]

    model = _base_model(target_snapshot)
    model["target_tree"] = {
        "state": "fresh",
        "root_id": root_id,
        "root": {
            "id": root_id,
            "row_generation": target_snapshot.row_generations[root_id],
            "source": "request.target_root_id + wpt.row.id",
            "parent": _clean_id(root_row.get("parent")),
        },
        "row_ids": selected_ids,
        "leaf_ids": target_leaves,
        "nodes": target_nodes,
        "integrity": {
            "parent_only": True,
            "dependency_edges_are_auxiliary": True,
            "fail_closed": False,
        },
    }

    if target_leaf_id is not None:
        leaf_id = _clean_id(target_leaf_id)
        if leaf_id not in selected or leaf_id not in target_leaves:
            return _stale_model(
                target_snapshot=target_snapshot,
                work_snapshot=work_snapshot,
                error="stale_target_leaf",
                expected_generation=expected,
                detail=f"target leaf is not a leaf in the requested target generation: {leaf_id}",
            )
        model["target_tree"]["focus_leaf_id"] = leaf_id

    requested_agent = _agent_identity(agent)
    if agent is None:
        model["work_tree"] = {
            "state": "not-requested",
            "root_id": None,
            "target_scope_root_id": root_id,
            "row_ids": [],
            "leaf_ids": [],
            "nodes": [],
            "identity": None,
        }
        return model

    assigned_agents = {
        _agent_identity(row.get("agent"))
        for row in target_snapshot.rows
        if _agent_identity(row.get("agent"))
    }
    if not requested_agent or requested_agent not in assigned_agents:
        model["ok"] = False
        model["stale"] = True
        model["error"] = "unknown_worktree"
        model["detail"] = "no canonical wpt.row.agent evidence exists for the requested worktree"
        model["work_tree"] = {
            "state": "unknown",
            "root_id": None,
            "target_scope_root_id": root_id,
            "row_ids": [],
            "leaf_ids": [],
            "nodes": [],
            "identity": {
                "state": "unknown",
                "key": _worktree_key(requested_agent),
                "agent": requested_agent or None,
                "source_field": "row.agent",
                "fail_closed": True,
            },
        }
        return model

    # Work Tree is intentionally agent-wide.  The requested target root is a
    # navigation context, not an implicit filter: a row assigned to this
    # agent under another target root is still part of the same agent
    # worktree. ``target_scoped_row_ids`` lets a caller render the
    # intersection without conflating the two planes.
    work_ids = sorted(
        row_id
        for row_id, row in rows_by_id.items()
        if _agent_identity(row.get("agent")) == requested_agent
    )
    work_leaves = [row_id for row_id in work_ids if not children.get(row_id)]
    target_scoped_work_ids = [row_id for row_id in selected_ids if row_id in work_ids]
    target_scoped_work_leaves = [row_id for row_id in target_scoped_work_ids if row_id in target_leaves]
    work_nodes = [
        _row_payload(
            rows_by_id[row_id],
            snapshot=work_snapshot,
            plane="agent-work-tree",
            target_root_id=_hierarchy_root(row_id, rows_by_id),
            is_leaf=row_id in work_leaves,
            ancestry=_ancestry(row_id, rows_by_id),
        )
        for row_id in work_ids
    ]
    model["work_tree"] = {
        "state": "fresh" if work_ids else "empty",
        "root_id": None,
        "target_scope_root_id": root_id,
        "target_scoped_row_ids": target_scoped_work_ids,
        "target_scoped_leaf_ids": target_scoped_work_leaves,
        "scope": "agent-wide",
        "row_ids": work_ids,
        "leaf_ids": work_leaves,
        "nodes": work_nodes,
        "identity": {
            "state": "assigned" if work_ids else "empty",
            "key": _worktree_key(requested_agent),
            "agent": requested_agent,
            "source_field": "row.agent",
            "row_ids": work_ids,
            "fail_closed": not bool(work_ids),
        },
    }
    if target_leaf_id is not None:
        leaf_id = _clean_id(target_leaf_id)
        model["work_tree"]["focus_leaf_id"] = leaf_id if leaf_id in work_ids else None
    return model


def build_read_model(
    snapshot: BoardSnapshot,
    *,
    target_root_id: str | None,
    agent: str | None = None,
    expected_generation: str | None = None,
    target_leaf_id: str | None = None,
) -> dict[str, Any]:
    """Project both planes from one already-bound snapshot."""

    return build_same_generation_read_model(
        snapshot,
        snapshot,
        target_root_id=target_root_id,
        agent=agent,
        expected_generation=expected_generation,
        target_leaf_id=target_leaf_id,
    )


def read_same_generation_model(
    board_path: Path | str | None = None,
    *,
    target_root_id: str | None,
    agent: str | None = None,
    expected_generation: str | None = None,
    target_leaf_id: str | None = None,
) -> dict[str, Any]:
    """Read one canonical board and build both Workbench planes from it."""

    snapshot = read_board_snapshot(board_path)
    return build_read_model(
        snapshot,
        target_root_id=target_root_id,
        agent=agent,
        expected_generation=expected_generation,
        target_leaf_id=target_leaf_id,
    )


# Friendly aliases for callers that use the shorter projection terminology.
read_snapshot = read_board_snapshot
project_same_generation = build_same_generation_read_model


__all__ = [
    "BOARD_GENERATION_PREFIX",
    "BoardSnapshot",
    "CONTRACT_ID",
    "ReadContractError",
    "SCHEMA_VERSION",
    "build_read_model",
    "build_same_generation_read_model",
    "check_snapshot_current",
    "project_same_generation",
    "read_board_snapshot",
    "read_same_generation_model",
    "read_snapshot",
    "snapshot_from_rows",
]
