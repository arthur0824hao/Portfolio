#!/usr/bin/env python3
"""Fail-closed readiness projection for one required experiment cohort.

This is deliberately read-only: callers provide the canonical manifest, typed
cards, result matrix, and a *scoped* ``ep operator-mode gate-scan`` JSON
receipt.  The tool never opens a pod, mutates EP state, or silently turns an
unreported candidate into READY.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

import yaml


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        value = yaml.safe_load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected YAML mapping")
    return value


def _load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected JSON object")
    return value


def _ids(items: list[Any], field: str) -> tuple[list[str], list[str]]:
    values: list[str] = []
    malformed: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            malformed.append(f"non-object:{index}")
            continue
        value = item.get(field)
        values.append(str(value) if value else "")
        if not value:
            malformed.append(f"<missing:{field}>")
    duplicates = sorted(value for value, count in Counter(values).items() if value and count > 1)
    return values, malformed + [f"duplicate:{value}" for value in duplicates]


def aggregate(manifest: dict[str, Any], cards_doc: dict[str, Any], matrix_doc: dict[str, Any],
              gate_scan: dict[str, Any]) -> dict[str, Any]:
    """Return a machine-readable current-cohort projection; never infer success."""
    issues: list[str] = []
    summary = manifest.get("summary")
    if not isinstance(summary, dict):
        issues.append("manifest.summary must be a mapping")
        summary = {}
    expected = summary.get("needs_rerun")
    if not isinstance(expected, int) or expected <= 0:
        issues.append("manifest.summary.needs_rerun must be a positive integer")

    cards = cards_doc.get("cards")
    matrix = matrix_doc.get("matrix")
    if not isinstance(cards, list):
        issues.append("cards.cards must be a list")
        cards = []
    if not isinstance(matrix, list):
        issues.append("matrix.matrix must be a list")
        matrix = []

    card_ids_raw, card_issues = _ids(cards, "card_id")
    matrix_ids_raw, matrix_issues = _ids(matrix, "cell_id")
    issues.extend(f"cards:{issue}" for issue in card_issues)
    issues.extend(f"matrix:{issue}" for issue in matrix_issues)
    card_ids = {item for item in card_ids_raw if item}
    matrix_ids = {item for item in matrix_ids_raw if item}
    if expected is not None and len(card_ids) != expected:
        issues.append(f"card count {len(card_ids)} != manifest needs_rerun {expected}")
    if expected is not None and len(matrix_ids) != expected:
        issues.append(f"matrix count {len(matrix_ids)} != manifest needs_rerun {expected}")
    for item in sorted(card_ids - matrix_ids):
        issues.append(f"matrix missing required card: {item}")
    for item in sorted(matrix_ids - card_ids):
        issues.append(f"matrix has card absent from typed cards: {item}")

    raw_results = gate_scan.get("results")
    if not isinstance(raw_results, list):
        issues.append("gate scan results must be a list")
        raw_results = []
    result_items = [item for item in raw_results if isinstance(item, dict)]
    if len(result_items) != len(raw_results):
        issues.append("gate scan results contain non-object entries")
    result_ids_raw, result_issues = _ids(result_items, "experiment_id")
    issues.extend(f"gate-scan:{issue}" for issue in result_issues)
    result_ids = {item for item in result_ids_raw if item}
    declared_candidates = gate_scan.get("candidate_count")
    if isinstance(declared_candidates, int) and declared_candidates != len(result_items):
        issues.append(
            f"gate scan candidate_count {declared_candidates} != result rows {len(result_items)}"
        )
    for item in sorted(card_ids - result_ids):
        issues.append(f"gate scan missing required cohort member: {item}")
    for item in sorted(result_ids - card_ids):
        issues.append(f"gate scan returned out-of-cohort member: {item}")

    actions = {
        str(card["card_id"]): card.get("action")
        for card in cards
        if isinstance(card, dict) and card.get("card_id")
    }
    result_status = {
        str(result["experiment_id"]): result.get("status")
        for result in result_items
        if result.get("experiment_id")
    }
    return {
        "ok": not issues,
        "expected_count": expected,
        "required_ids": sorted(card_ids),
        "actions": actions,
        "gate_status": result_status,
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--cards", required=True, type=Path)
    parser.add_argument("--matrix", required=True, type=Path)
    parser.add_argument("--gate-scan", required=True, type=Path,
                        help="scoped read-only `bh ep operator-mode gate-scan` JSON receipt")
    args = parser.parse_args()
    try:
        projection = aggregate(
            _load_yaml(args.manifest), _load_yaml(args.cards), _load_yaml(args.matrix),
            _load_json(args.gate_scan),
        )
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "issues": [str(exc)]}, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps(projection, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if projection["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
