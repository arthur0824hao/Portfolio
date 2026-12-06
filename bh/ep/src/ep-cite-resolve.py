#!/usr/bin/env python3
"""ep-cite-resolve — EP report-cite resolver (Lark 2026-07-08, Woodpecker W-25 Q1=A).

For each cited experiment NAME, returns whether the EP registry row EXISTS (+ status) AND the linked
BLUEPRINT (from the gene's note_contract.blueprint_dir/blueprint) with its resolved path + on-disk
existence, so Finch's report-cite lint can verify "this cited exp is real AND has a blueprint" in one
call instead of hand-checking the DB + hunting the note tree.

Usage:
  bh ep-cite-resolve <exp-name> [<exp-name> ...] [--json]
  bh ep-cite-resolve --name YUSHAN_D6V5_ELLIPTICPP_GATEATTR_S42 --json

Per-name result: {name, registry_row_exists, status, experiment_yaml_exists,
                  blueprint:{declared, path, exists}, node_graph:{path, exists}}
exit 0 = every name resolved (row exists AND blueprint exists); 1 = at least one gap.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EP_ROOT = Path("<WORK_ROOT>/Project/ExperimentPipeline")
if str(EP_ROOT) not in sys.path:
    sys.path.insert(0, str(EP_ROOT))


def _resolve_one(db, ext_root: Path, name: str) -> dict:
    exp = db.get_experiment(name)
    exists = bool(exp)
    status = exp.get("status") if isinstance(exp, dict) else None

    yaml_path = ext_root / "experiments" / name / "experiment.yaml"
    bp = {"declared": None, "path": None, "exists": False}
    ng = {"path": None, "exists": False}
    if yaml_path.is_file():
        try:
            import yaml  # type: ignore[import-untyped]
            payload = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            nc = payload.get("note_contract") if isinstance(payload.get("note_contract"), dict) else {}
            bp_dir = str(nc.get("blueprint_dir") or "").strip()
            bp_file = str(nc.get("blueprint") or "").strip()
            if bp_dir and bp_file:
                # note_contract paths are relative to the project note root = the FraudDetect root
                # (external_experiment_root's parent), e.g. note/Blueprint/<file>.
                proj_root = ext_root.parent
                bp_path = (proj_root / bp_dir / bp_file).resolve()
                bp = {"declared": f"{bp_dir}/{bp_file}", "path": str(bp_path), "exists": bp_path.is_file()}
        except Exception as exc:  # noqa: BLE001
            bp["error"] = f"{type(exc).__name__}: {exc}"

    # best-effort node-graph link (Workbench visual): a <name>.node-graph.json under the WB examples dir
    ng_candidate = (
        Path("<WORK_ROOT>/.bh/Workbench/website/static/examples")
        / f"{name}.node-graph.json"
    )
    ng = {"path": str(ng_candidate), "exists": ng_candidate.is_file()}

    return {
        "name": name, "registry_row_exists": exists, "status": status,
        "experiment_yaml_exists": yaml_path.is_file(), "blueprint": bp, "node_graph": ng,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--name", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    names = list(args.names) + list(args.name)
    if not names:
        print(json.dumps({"ok": False, "error": "no experiment name(s) given"}, ensure_ascii=True))
        return 2

    from ep.engine.db_registry import DBExperimentsDB
    from ep.engine.runtime_config import get_external_experiment_root
    db = DBExperimentsDB()
    ext_root = Path(get_external_experiment_root())

    results = [_resolve_one(db, ext_root, str(n).strip()) for n in names if str(n).strip()]
    all_ok = all(r["registry_row_exists"] and r["blueprint"]["exists"] for r in results)

    if args.json:
        print(json.dumps({"ok": all_ok, "results": results}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            row = "row✓" if r["registry_row_exists"] else "row✗"
            bpe = "bp✓" if r["blueprint"]["exists"] else "bp✗"
            print(f"{row} {bpe} {r['name']}  status={r['status']}  blueprint={r['blueprint']['declared'] or '-'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
