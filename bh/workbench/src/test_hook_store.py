"""TDD contract for the authenticated Workbench Hook Store toggle."""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hook_store import HookStoreError, toggle_enabled


def _write_registry(path: Path) -> None:
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "hooks": [
                    {"name": "alpha", "enabled": True, "events": ["SessionStart"]},
                    {"name": "beta", "enabled": False, "events": ["Stop"]},
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_toggle_enabled_changes_only_named_hook_and_renders_all_platforms(tmp_path: Path) -> None:
    registry = tmp_path / "registry.yaml"
    _write_registry(registry)
    calls: list[tuple[str, Path]] = []

    result = toggle_enabled(
        registry,
        "alpha",
        False,
        renderer=lambda platform, path: calls.append((platform, path)),
    )

    doc = yaml.safe_load(registry.read_text(encoding="utf-8"))
    assert [h["enabled"] for h in doc["hooks"]] == [False, False]
    assert result == {"name": "alpha", "enabled": False, "rendered_platforms": ["cc", "codex", "oc"]}
    assert [platform for platform, _ in calls] == ["cc", "codex", "oc"]
    assert not list(tmp_path.glob(".registry.yaml.*.tmp"))


def test_toggle_enabled_rejects_unknown_hook_without_mutating_registry(tmp_path: Path) -> None:
    registry = tmp_path / "registry.yaml"
    _write_registry(registry)
    before = registry.read_bytes()

    with pytest.raises(HookStoreError, match="unknown hook"):
        toggle_enabled(registry, "missing", True, renderer=lambda *_: None)

    assert registry.read_bytes() == before


def test_toggle_enabled_requires_boolean(tmp_path: Path) -> None:
    registry = tmp_path / "registry.yaml"
    _write_registry(registry)

    with pytest.raises(HookStoreError, match="boolean"):
        toggle_enabled(registry, "alpha", "false", renderer=lambda *_: None)  # type: ignore[arg-type]
