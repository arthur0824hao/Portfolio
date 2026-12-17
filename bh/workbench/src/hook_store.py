"""Bounded Workbench Hook Store mutation and adapter-render contract."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

import yaml


class HookStoreError(ValueError):
    """Fail-closed validation or adapter-render error."""


Renderer = Callable[[str, Path], object]


def _load(path: Path) -> dict:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        raise HookStoreError(f"hook registry unreadable: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("hooks"), list):
        raise HookStoreError("hook registry has no hooks list")
    return doc


def _atomic_write(path: Path, content: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(raw_tmp)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _default_renderer(platform: str, registry_path: Path) -> str:
    bh = shutil.which("bh") or str(Path.home() / "miniconda3" / "bin" / "bh")
    proc = subprocess.run(
        [bh, "hook-adapter", "--platform", platform, "--registry", str(registry_path)],
        cwd=str(registry_path.parents[5]) if len(registry_path.parents) > 5 else None,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise HookStoreError(f"hook-adapter {platform} failed: {detail[:300]}")
    return proc.stdout.strip()


def toggle_enabled(
    registry_path: Path,
    name: str,
    enabled: bool,
    *,
    renderer: Renderer | None = None,
) -> dict:
    """Toggle exactly one registry hook, then rerender cc/codex/oc atomically.

    A failed adapter render restores the previous registry bytes. No service restart is
    performed here; lifecycle/deploy remains a separate owner-gated operation.
    """
    if not isinstance(name, str) or not name.strip():
        raise HookStoreError("hook name required")
    if not isinstance(enabled, bool):
        raise HookStoreError("enabled must be boolean")
    path = Path(registry_path)
    if not path.exists():
        raise HookStoreError(f"hook registry not found: {path}")

    original = path.read_bytes()
    mode = path.stat().st_mode & 0o777
    doc = _load(path)
    target = next((h for h in doc["hooks"] if isinstance(h, dict) and h.get("name") == name), None)
    if target is None:
        raise HookStoreError(f"unknown hook: {name}")
    target["enabled"] = enabled
    rendered_doc = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True).encode("utf-8")
    _atomic_write(path, rendered_doc, mode)

    render = renderer or _default_renderer
    platforms = ["cc", "codex", "oc"]
    try:
        for platform in platforms:
            render(platform, path)
    except Exception as exc:  # noqa: BLE001
        _atomic_write(path, original, mode)
        if isinstance(exc, HookStoreError):
            raise
        raise HookStoreError(f"hook-adapter render failed: {exc}") from exc

    return {"name": name, "enabled": enabled, "rendered_platforms": platforms}
