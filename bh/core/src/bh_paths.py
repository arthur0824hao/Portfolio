#!/usr/bin/env python3
"""Canonical BH path helpers. The .tkt -> .bh migration is COMPLETE — .bh is the sole
live root (.tkt no longer exists on disk). detect_work_root keys on .bh only (P-Aster-216,
Finch 2026-05-30); runtime_targets/symlink_state below retain .tkt as the historical
migration-source manifest (do not treat as live paths)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def detect_work_root(start: str | Path | None = None) -> Path:
    raw = start or os.environ.get("WORK_ROOT") or Path.cwd()
    path = Path(raw).expanduser().resolve()
    candidates = [path, *path.parents]
    for candidate in candidates:
        # D15 (2026-07-09): a directory literally named ".bh" is NEVER the Work root — the real root is
        # its parent (.../Work). Without this guard, once a ".bh/.bh" shadow exists (created by a stray
        # WORK_ROOT=.../.bh or cwd=.bh invocation), candidate=.../Work/.bh sees its own .bh/.bh subdir and
        # resolves here, so every __file__-based call inside .bh writes to .bh/.bh — a SELF-PERPETUATING
        # doubled-path shadow. Skipping ".bh"-named candidates breaks the loop (mem: D15-workroot-nested-shadow).
        if candidate.name == ".bh":
            continue
        if (candidate / ".bh").exists():   # P-Aster-216: .bh is sole live root (.tkt retired/gone)
            return candidate
    raise RuntimeError(f"could not locate Work root from {path}")


def rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def runtime_targets(root: Path) -> list[dict[str, Any]]:
    return [
        {
            "name": "scripts",
            "source": root / ".tkt" / "scripts",
            "legacy": root / ".tkt-core" / "scripts",
            "destination": root / ".bh" / "scripts",
            "classification": "runtime-script",
            "owner": "Finch",
            "risk": "high",
            "reason": "live cron/WAG/inbox/WPT callers still enter here; migrate through wrappers before root overlay swap",
            "reversible": "yes",
        },
        {
            "name": "sentinel-state",
            "source": root / ".tkt" / "sentinel-state",
            "legacy": root / ".tkt-core" / "sentinel-state",
            "destination": root / ".bh" / "state",
            "classification": "runtime-state",
            "owner": "Finch",
            "risk": "high",
            "reason": "live state files include WPT TSV, pane sensors, and Workbench cache; move only after readers are switched",
            "reversible": "yes",
        },
        {
            "name": "sentinel-log",
            "source": root / ".tkt" / "sentinel-log",
            "legacy": root / ".tkt-core" / "sentinel-log",
            "destination": root / ".bh" / "log",
            "classification": "runtime-log",
            "owner": "Finch",
            "risk": "medium",
            "reason": "logs can be dual-written or rotated after readers no longer depend on .tkt/sentinel-log",
            "reversible": "yes",
        },
        {
            "name": "iron-rules",
            "source": root / ".tkt" / "IRON_RULES.md",
            "legacy": root / ".tkt-core" / "IRON_RULES.md",
            "destination": root / ".bh" / "books" / "iron_rules.yaml",
            "classification": "operator-book",
            "owner": "Finch",
            "risk": "medium",
            "reason": "books/ now has a canonical handle while full rule text remains in .bh/policies/IRON_RULES.md",
            "reversible": "yes",
        },
    ]


def symlink_state(path: Path) -> dict[str, Any]:
    exists = path.exists()
    is_symlink = path.is_symlink()
    target = os.readlink(path) if is_symlink else ""
    resolved = path.resolve(strict=False)
    return {
        "path": path,
        "exists": exists,
        "is_symlink": is_symlink,
        "target": target,
        "resolved": resolved,
        "path_doubled": ".tkt/.tkt" in path.as_posix() or ".tkt/.tkt" in resolved.as_posix(),
    }
