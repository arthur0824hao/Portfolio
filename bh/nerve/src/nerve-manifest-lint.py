#!/usr/bin/env python3
"""Shared fail-closed resolver for source-observed nerve dependencies."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3]))
DEFAULT_REGISTRY = WORK_ROOT / ".bh/registry/nerve-registry.yaml"


def _load_registry(path: Path) -> dict:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("registry must be a mapping with an entries list")
    return data


def _duplicate_names(registry: dict) -> set[str]:
    counts = {}
    for entry in registry.get("entries", []):
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            name = entry["name"]
            counts[name] = counts.get(name, 0) + 1
    return {name for name, count in counts.items() if count > 1}


def _entries_by_name(registry: dict) -> dict:
    duplicates = _duplicate_names(registry)
    return {
        entry["name"]: entry
        for entry in registry.get("entries", [])
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        and entry["name"] not in duplicates
    }


def compute_layers(registry: dict) -> dict:
    """Resolve only classified atoms and source-observed call/import compositions.

    L0 requires explicit sensor/motor evidence. Manual tier/layer/calls fields are
    never consulted. Composition depth is exactly 1 + max(child depths), without
    a cap; depth greater than L3 remains explicit and has no L0-L3 layer.
    """
    entries = registry.get("entries", [])
    if not isinstance(entries, list):
        raise ValueError("registry entries must be a list")
    by_name = _entries_by_name(registry)
    duplicate_names = _duplicate_names(registry)
    aliases: dict[str, str] = {}
    alias_collisions: set[str] = set()
    for name, entry in by_name.items():
        for alias in entry.get("aliases", []):
            if not isinstance(alias, str) or not alias:
                continue
            prior = alias if alias in by_name else aliases.get(alias)
            if prior is not None and prior != name:
                alias_collisions.add(alias)
            else:
                aliases[alias] = name

    observed: dict[str, list[str]] = {}
    issues: dict[str, list[str]] = {
        name: ["duplicate-canonical-name"] for name in duplicate_names
    }
    for name, entry in by_name.items():
        raw_observed = entry.get("observed_calls", [])
        if raw_observed is None:
            raw_observed = []
        if not isinstance(raw_observed, list) or any(
                not isinstance(child, str) or not child for child in raw_observed):
            issues.setdefault(name, []).append("observed-calls-must-be-list-of-nonempty-names")
            raw_observed = []
        observed[name] = sorted({child if child in by_name else aliases.get(child, child)
                                 for child in raw_observed})
        source = entry.get("source_observation")
        if isinstance(source, dict) and source.get("state") == "UNKNOWN":
            source_issues = source.get("issues") or ["source-observation-unknown"]
            issues.setdefault(name, []).extend(f"source-observation:{item}" for item in source_issues)
        issues.setdefault(name, []).extend(
            item for item in entry.get("classification_issues", []) if isinstance(item, str))

    dependencies = {name: observed[name] for name in by_name}
    depths: dict[str, int] = {}
    layers: dict[str, str] = {}
    visiting: list[str] = []

    def add_issue(name: str, detail: str) -> None:
        items = issues.setdefault(name, [])
        if detail not in items:
            items.append(detail)

    for alias in sorted(alias_collisions):
        for name, entry in by_name.items():
            if alias in entry.get("aliases", []):
                add_issue(name, f"ambiguous-alias:{alias}")

    def resolve(name: str) -> int | None:
        if name in depths:
            return depths[name]
        if name in visiting:
            cycle = visiting[visiting.index(name):] + [name]
            detail = "cycle:" + "->".join(cycle)
            for member in cycle:
                add_issue(member, detail)
            return None
        if name not in by_name:
            return None
        visiting.append(name)
        entry = by_name[name]
        children = dependencies[name]
        child_depths: list[int] = []
        for child in children:
            if child not in by_name:
                add_issue(name, f"unknown-dependency:{child}")
                continue
            depth = resolve(child)
            if depth is None:
                add_issue(name, f"unresolved-dependency:{child}")
            else:
                child_depths.append(depth)

        kind = entry.get("node_kind", "unclassified")
        if kind == "primitive":
            if entry.get("primitive_class") not in {"sensor", "motor"}:
                add_issue(name, "primitive-class-must-be-sensor-or-motor")
            if children:
                add_issue(name, "primitive-has-dependencies")
                depth = None
            else:
                depth = 0
        elif children:
            depth = 1 + max(child_depths) if len(child_depths) == len(children) else None
        else:
            add_issue(name, "unclassified-leaf-is-not-an-atomic-primitive")
            depth = None

        visiting.pop()
        if issues.get(name) or depth is None:
            return None
        depths[name] = depth
        if depth <= 3:
            layers[name] = f"L{depth}"
        else:
            add_issue(name, f"depth-exceeds-L3:{depth}")
        return depth

    for name in sorted(by_name):
        resolve(name)
    all_names = {
        entry["name"] for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    invalid_entries = [
        {"index": index, "issue": "entry-name-required"}
        for index, entry in enumerate(entries)
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]
    ]
    for issue in invalid_entries:
        issues[f"entry-index:{issue['index']}"] = [issue["issue"]]
    return {
        "layers": layers,
        "depths": depths,
        "issues": {name: sorted(set(values)) for name, values in sorted(issues.items()) if values},
        "dependencies": dependencies,
        "unresolved": sorted(all_names - layers.keys()),
        "over_l3": sorted(name for name, depth in depths.items() if depth > 3),
        "invalid_entries": invalid_entries,
    }


def check_registration(registry: dict, name: str) -> dict:
    all_names = {
        entry["name"] for entry in registry.get("entries", [])
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    by_name = _entries_by_name(registry)
    if name not in all_names:
        return {"ok": False, "name": name, "error": "not-found"}
    result = compute_layers(registry)
    if name not in by_name:
        return {"ok": False, "name": name,
                "problems": result["issues"].get(name, ["duplicate-canonical-name"])}
    if name not in result["layers"]:
        return {"ok": False, "name": name,
                "problems": result["issues"].get(name, ["computed-layer-unresolved"])}
    return {
        "ok": True, "name": name, "layer": result["layers"][name],
        "depth": result["depths"][name], "node_kind": by_name[name].get("node_kind"),
        "primitive_class": by_name[name].get("primitive_class"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("compute-layers")
    p1.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p1.add_argument("--json", action="store_true")
    p2 = sub.add_parser("check")
    p2.add_argument("name")
    p2.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p2.add_argument("--json", action="store_true")
    args = ap.parse_args()
    registry = _load_registry(Path(args.registry))
    if args.cmd == "compute-layers":
        result = compute_layers(registry)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"registered={len(registry['entries'])} "
                  f"resolved={len(result['layers'])} unresolved={len(result['unresolved'])} "
                  f"over_l3={len(result['over_l3'])}")
        return 2 if result["issues"] else 0
    if args.cmd == "check":
        result = check_registration(registry, args.name)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif result["ok"]:
            print(f"OK {args.name}: {result['layer']} depth={result['depth']}")
        else:
            print(f"FAIL {args.name}: {', '.join(result.get('problems', []))}")
        return 0 if result["ok"] else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
