from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _require(mapping: dict[str, Any], key: str, errors: list[str]) -> Any:
    value = mapping.get(key)
    if value in (None, "", []):
        errors.append(f"missing:{key}")
    return value


def validate_neural_contract(root: Path) -> dict[str, Any]:
    neural_dir = root / "registry" / "neural"
    schema_path = neural_dir / "registry.schema.yaml"
    registry_path = neural_dir / "registry.yaml"
    fixtures_path = neural_dir / "fixtures.yaml"

    errors: list[str] = []
    required_files = [schema_path, registry_path, fixtures_path]
    missing_files = [str(path) for path in required_files if not path.exists()]
    if missing_files:
        return {
            "status": "error",
            "bundle": "B-neural-pathway-contract-v12",
            "contract_valid": False,
            "errors": [f"missing-file:{item}" for item in missing_files],
        }

    schema = _load_yaml(schema_path)
    registry = _load_yaml(registry_path)
    fixtures = _load_yaml(fixtures_path)

    if schema.get("schema_version") != 1:
        errors.append("invalid:schema.schema_version")
    if registry.get("schema_version") != 1:
        errors.append("invalid:registry.schema_version")
    if fixtures.get("schema_version") != 1:
        errors.append("invalid:fixtures.schema_version")

    hierarchy = _require(registry, "hierarchy", errors)
    if isinstance(hierarchy, dict):
        for key in ("atom_motor", "atom_sensor", "nerve", "pathway", "organ_reflex"):
            _require(hierarchy, key, errors)

    close_gate = _require(registry, "close_gate_language", errors)
    if isinstance(close_gate, dict):
        expected = {
            "myelination_debt": "raw atom repetition creates myelination debt",
            "pathway_receipt_gate": "pathway close needs receipt or Arthur-visible event when it affects Arthur",
            "organ_reflex_boundary": "organ reflex may call pathways only",
        }
        for key, expected_value in expected.items():
            actual = close_gate.get(key)
            if actual != expected_value:
                errors.append(f"invalid:close_gate_language.{key}")

    fixture_rows = fixtures.get("fixtures")
    if not isinstance(fixture_rows, list):
        errors.append("invalid:fixtures.fixtures")
        fixture_rows = []
    fixture_ids = {row.get("id") for row in fixture_rows if isinstance(row, dict)}
    for fixture_id in {
        "tmux-send-atom",
        "compact-session",
        "agent-restart",
        "arthur-workbench",
        "memory-mcp-selfheal",
        "bh-cns-component-registry",
        "bh-cns-consciousness-bootstrap",
    }:
        if fixture_id not in fixture_ids:
            errors.append(f"missing:fixture.{fixture_id}")

    taxonomy = _require(registry, "taxonomy_alignment", errors)
    if isinstance(taxonomy, dict):
        projection_taxonomy = taxonomy.get("projection_taxonomy")
        expected_projection = ["nerve", "organ", "circulation", "mixed", "skin", "immune", "endocrine"]
        if projection_taxonomy != expected_projection:
            errors.append("invalid:taxonomy_alignment.projection_taxonomy")

    return {
        "status": "ok" if not errors else "error",
        "bundle": "B-neural-pathway-contract-v12",
        "contract_valid": len(errors) == 0,
        "errors": errors,
    }
