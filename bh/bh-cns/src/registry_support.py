from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


REQUIRED_W3_FIELDS = (
    "owner",
    "effect_surface",
    "cadence",
    "ttl",
    "bypass_policy",
    "last_fire",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def atomic_write_yaml(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(rendered)
        temp_path = Path(handle.name)
    temp_path.replace(path)


def load_yaml_mapping(path: Path, *, default: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.exists():
        return dict(default or {})
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        return dict(default or {})
    return loaded


def read_crontab_lines(capture_path: Path | None = None) -> list[str]:
    if capture_path is not None and capture_path.exists():
        return capture_path.read_text(encoding="utf-8").splitlines()
    result = subprocess.run(
        ["crontab", "-l"], capture_output=True, text=True, timeout=30, check=False
    )
    if result.returncode != 0:
        stderr = result.stderr.lower()
        if "no crontab" in stderr or not result.stdout.strip():
            return []
    return result.stdout.splitlines()


def infer_owner(text: str) -> str:
    lowered = str(text or "").lower()
    for owner in (
        "finch",
        "wren",
        "lark",
        "sisyphus",
        "daedalus",
        "talos",
        "cerberus",
        "arthur",
        "hermes",
    ):
        if owner in lowered:
            return owner
    return "unknown"


def infer_effect_surface(text: str) -> str:
    lowered = str(text or "").lower()
    if "inbox" in lowered:
        return "inbox"
    if any(token in lowered for token in ("send-keys", "send-to-pane", "pane", "autowake")):
        return "pane"
    if any(token in lowered for token in ("postgres", "psql", "db", "memory_store")):
        return "db"
    if "worker" in lowered:
        return "worker"
    if any(token in lowered for token in ("arthur", "discord", "page")):
        return "arthur-ping"
    if any(token in lowered for token in (".md", ".yaml", ".json", ".txt", "/")):
        return "file"
    return "unknown"


def make_entry(
    *,
    name: str,
    owner: str,
    effect_surface: str,
    cadence: str,
    ttl: str,
    bypass_policy: str,
    last_fire: str,
    source_kind: str,
    source_path: str,
    notes: str | None = None,
    status: str = "active",
) -> dict[str, Any]:
    entry_id = hashlib.sha1(f"{source_kind}|{source_path}|{name}|{cadence}".encode("utf-8")).hexdigest()[:12]
    payload = {
        "id": entry_id,
        "name": name,
        "owner": owner,
        "effect_surface": effect_surface,
        "cadence": cadence,
        "ttl": ttl,
        "bypass_policy": bypass_policy,
        "last_fire": last_fire,
        "source_kind": source_kind,
        "source_path": source_path,
        # dispatcher (bh-cns-cron-dispatcher.load_registry) loads ONLY entries with status=="active";
        # an entry without status is SILENTLY DROPPED (registered but never fires). Default active so a
        # manual `cron register` is dispatcher-visible without hand-backfill (Finch 2026-06-06, memory:24147).
        "status": status,
    }
    if notes:
        payload["notes"] = notes
    return payload


def missing_required_fields(entry: dict[str, Any]) -> list[str]:
    missing = []
    for field in REQUIRED_W3_FIELDS:
        value = entry.get(field)
        if value is None or str(value).strip() == "":
            missing.append(field)
    return missing


def parse_hook_commands(home_root: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    claude_settings = home_root / ".claude" / "settings.json"
    if claude_settings.exists():
        try:
            loaded = json.loads(claude_settings.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            loaded = {}
        hooks = loaded.get("hooks", {}) if isinstance(loaded, dict) else {}
        if isinstance(hooks, dict):
            for event, commands in hooks.items():
                if not isinstance(commands, list):
                    continue
                for index, item in enumerate(commands, start=1):
                    command = str(item.get("command") or "") if isinstance(item, dict) else str(item)
                    entries.append(
                        make_entry(
                            name=f"claude-{event.lower()}-{index}",
                            owner=infer_owner(command),
                            effect_surface=infer_effect_surface(command),
                            cadence=f"event-hook:{event}",
                            ttl="persistent",
                            bypass_policy="incident-required",
                            last_fire="unknown",
                            source_kind="hook-config",
                            source_path=str(claude_settings),
                            notes=str(command),
                        )
                    )
    codex_hooks = home_root / ".codex" / "hooks.json"
    if codex_hooks.exists():
        try:
            loaded = json.loads(codex_hooks.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            loaded = {}
        hooks = loaded.get("hooks", []) if isinstance(loaded, dict) else []
        if isinstance(hooks, list):
            for index, item in enumerate(hooks, start=1):
                if not isinstance(item, dict):
                    continue
                command = str(item.get("command") or "")
                event = str(item.get("event") or "hook")
                entries.append(
                    make_entry(
                        name=f"codex-{event.lower()}-{index}",
                        owner=infer_owner(command),
                        effect_surface=infer_effect_surface(command),
                        cadence=f"event-hook:{event}",
                        ttl="persistent",
                        bypass_policy="incident-required",
                        last_fire="unknown",
                        source_kind="hook-config",
                        source_path=str(codex_hooks),
                        notes=command,
                    )
                )
    return entries
