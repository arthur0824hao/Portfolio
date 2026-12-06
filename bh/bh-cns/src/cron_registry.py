from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from modules.registry_support import (
    atomic_write_yaml,
    infer_effect_surface,
    infer_owner,
    load_yaml_mapping,
    make_entry,
    missing_required_fields,
    parse_hook_commands,
    read_crontab_lines,
    utc_now_iso,
)


DEFAULT_WORK_ROOT = Path("<WORK_ROOT>")


def skill_root(default_root: Path) -> Path:
    return Path(os.environ.get("BH_CNS_SKILL_ROOT", str(default_root))).resolve()


def work_root() -> Path:
    return Path(os.environ.get("BH_CNS_WORK_ROOT", str(DEFAULT_WORK_ROOT))).resolve()


def home_root() -> Path:
    return Path(os.environ.get("BH_CNS_HOME", str(Path.home()))).resolve()


def crontab_capture() -> Path | None:
    raw = os.environ.get("BH_CNS_CRONTAB_CAPTURE")
    return Path(raw).resolve() if raw else None


def cron_registry_dir(root: Path) -> Path:
    return root / "registry" / "cron"


def state_path(root: Path) -> Path:
    return cron_registry_dir(root) / "state.yaml"


def discovered_path(root: Path) -> Path:
    return cron_registry_dir(root) / "discovered.yaml"


def ensure_runtime_files(root: Path) -> None:
    state = state_path(root)
    if not state.exists():
        atomic_write_yaml(
            state,
            {
                "schema_version": 1,
                "bundle": "B-bhcns-02-cron-registry-inventory",
                "entries": [],
            },
        )
    discovered = discovered_path(root)
    if not discovered.exists():
        atomic_write_yaml(
            discovered,
            {
                "schema_version": 1,
                "generated_at": None,
                "entries": [],
            },
        )


def parse_crontab_entries(lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for index, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 6:
            continue
        cadence = " ".join(parts[:5])
        command = " ".join(parts[5:])
        entries.append(
            make_entry(
                name=f"crontab-line-{index}",
                owner=infer_owner(command),
                effect_surface=infer_effect_surface(command),
                cadence=cadence,
                ttl="persistent",
                bypass_policy="incident-required",
                last_fire="unknown",
                source_kind="crontab",
                source_path="user-crontab",
                notes=command,
            )
        )
    return entries


def parse_work_script_entries(root: Path) -> list[dict[str, Any]]:
    scripts_root = root / ".bh" / "scripts"
    entries: list[dict[str, Any]] = []
    if not scripts_root.exists():
        return entries
    for path in sorted(scripts_root.glob("*.sh")):
        entries.append(
            make_entry(
                name=path.stem,
                owner=infer_owner(str(path)),
                effect_surface=infer_effect_surface(str(path)),
                cadence="shadow-script",
                ttl="persistent",
                bypass_policy="incident-required",
                last_fire="unknown",
                source_kind="work-script",
                source_path=str(path),
            )
        )
    return entries


def refresh_discovered_inventory(root: Path) -> dict[str, Any]:
    ensure_runtime_files(root)
    entries = (
        parse_crontab_entries(read_crontab_lines(crontab_capture()))
        + parse_work_script_entries(work_root())
        + parse_hook_commands(home_root())
    )
    payload = {
        "schema_version": 1,
        "generated_at": utc_now_iso(),
        "entries": entries,
    }
    atomic_write_yaml(discovered_path(root), payload)
    return payload


def load_state(root: Path) -> dict[str, Any]:
    ensure_runtime_files(root)
    return load_yaml_mapping(state_path(root), default={"schema_version": 1, "entries": []})


def list_entries(root: Path) -> dict[str, Any]:
    discovered = refresh_discovered_inventory(root)
    state = load_state(root)
    state_entries = state.get("entries", []) if isinstance(state.get("entries"), list) else []
    discovered_entries = (
        discovered.get("entries", []) if isinstance(discovered.get("entries"), list) else []
    )
    return {
        "status": "ok",
        "action": "list",
        "bundle": "B-bhcns-02-cron-registry-inventory",
        "entries": [*state_entries, *discovered_entries],
        "state_file": str(state_path(root)),
        "discovered_file": str(discovered_path(root)),
        "manual_entry_count": len(state_entries),
        "discovered_entry_count": len(discovered_entries),
    }


def register_entry(
    root: Path,
    *,
    name: str,
    owner: str,
    effect_surface: str,
    cadence: str,
    ttl: str,
    bypass_policy: str,
    last_fire: str,
    source_path: str,
) -> dict[str, Any]:
    state = load_state(root)
    entries = state.get("entries", []) if isinstance(state.get("entries"), list) else []
    next_entry = make_entry(
        name=name,
        owner=owner,
        effect_surface=effect_surface,
        cadence=cadence,
        ttl=ttl,
        bypass_policy=bypass_policy,
        last_fire=last_fire,
        source_kind="manual-register",
        source_path=source_path,
    )
    filtered = [
        entry
        for entry in entries
        if not (
            isinstance(entry, dict)
            and entry.get("name") == name
            and entry.get("source_path") == source_path
        )
    ]
    filtered.append(next_entry)
    state["entries"] = filtered
    state["updated_at"] = utc_now_iso()
    atomic_write_yaml(state_path(root), state)
    return {
        "status": "ok",
        "action": "register",
        "bundle": "B-bhcns-02-cron-registry-inventory",
        "entry": next_entry,
        "state_file": str(state_path(root)),
    }


def verify_entries(root: Path) -> dict[str, Any]:
    listing = list_entries(root)
    entries = listing["entries"]
    violations: list[dict[str, Any]] = []
    for entry in entries:
        missing = missing_required_fields(entry)
        if missing:
            violations.append(
                {
                    "name": entry.get("name"),
                    "source_path": entry.get("source_path"),
                    "missing": missing,
                }
            )
    return {
        "status": "ok" if not violations else "error",
        "action": "verify",
        "bundle": "B-bhcns-02-cron-registry-inventory",
        "checked_entries": len(entries),
        "missing_required_fields": sum(len(item["missing"]) for item in violations),
        "violations": violations,
        "state_file": listing["state_file"],
        "discovered_file": listing["discovered_file"],
    }
