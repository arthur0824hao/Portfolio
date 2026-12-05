---
name: sk-router
description: "L0 router — the sole resident skill-plane entry. Reads L1 metadata, selects L2 skill bodies, and loads L3 references/scripts/assets only on demand."
license: MIT
metadata:
  owner: finch
  status: active
  layer: L0
  version: "2.0.0"
---

# sk-router — sole L0 entry

`sk-router` is the only resident/injected skill-plane body. It contains routing procedure only; task catalogs live in machine-readable L1 metadata.

## Layer contract

1. **L0** — this file only. Always enter here; no debug/EP bypass.
2. **L1** — read `l1/task-routing.json` and `skills/skills-index.json`. L1 contains metadata/decision edges only, never skill prose.
3. **L2** — load only the selected `<skill>/SKILL.md` body resolved through the canonical index.
4. **L3** — load only references/scripts/assets explicitly needed by that selected L2 body.

Runtime discovery faces may contain only `sk-router`. The canonical `bh-skills` tree or a project sidecar may cache L2/L3 source, but cache presence is not resident injection.

## Resolve

- Normal tasks: run `runtime/layer_router.py resolve-task --task "..."` or apply the same deterministic L1 metadata rules.
- EP/debug tasks: the resolver uses `debug_ep` metadata mode to bound matching work; it still traverses L0 → L1 → selected L2.
- Explicit skill name: validate it against `skills-index.json`; unknown, missing, duplicate, or non-L2 targets fail closed.
- If no deterministic route exists, return `ROUTE_NOT_FOUND`; do not guess or preload more skill bodies.
- `runtime/layer_router.py validate-layer-contract [--index PATH]` validates a
  supplied candidate or the canonical index. Every indexed body must exist under
  the skill root; an empty, malformed, escaping, or missing-body catalog fails
  closed rather than falling back to the default index.
- Runtime metadata, projection contract and epoch schema are relative to the
  resolved router directory, not cwd or a fixed repository depth. The catalog is
  `skills-index.json` under `projection-contract.json:runtime_layout.skills_root`
  (`..` in canonical source and symlink faces). A detached Harness L0 snapshot
  must bind this root explicitly to its local canonical skills cache; copying
  the router alone does not copy or preload L2/L3.
- Research figures (`架構圖`, `研究圖`, `論文圖`, `architecture figure`,
  `design.academic`, `CL.Design.academic`) select `paper-figure` plus
  `paper-color-palette` under selected GLOBAL section 七 R131L7. Complete
  academic phrases outrank generic BH/app and manuscript routes; English
  identifiers require boundaries, not partial token overlap. `bh design` still
  selects the Open Design app operator, not academic content creation.

## State-sync boundary

Bundle/roadmap mutation remains owned by `skill-system-tkt`. L1 may route roadmap-sync intent to that L2 and may carry read-only state metadata, but router metadata never becomes workflow truth.

## Release boundary

Fleet rollout requires a content-addressed skill-plane epoch matching `release-epoch.schema.json`. Raven supplies the five-field binding; PO-Heron registers it in the selected Harness to establish acceptance. `lead_acceptance_pointer` is `harness:<revision>#REGISTRY/CAPABILITIES.skill_plane.epochs.<epoch_id>`; revision is `rN` or an exact 64-hex Harness revision, and the runtime requires the anchor to match `epoch_id`. Retired `Work#N:N` pointers are rejected.

The first registered epoch uses `GENESIS` as predecessor and its source parent as `rollback_locator`. Later source successors require their own registration. Input validation, source selection, registry acceptance, fleet adoption and human acceptance are separate receipts; source merge or a validator `PASS` does not establish the others.

## Canonical artifacts

- L1 route metadata: `l1/task-routing.json`
- Body catalog: `../skills-index.json`
- Runtime projection: `projection-contract.json`
- Release protocol: `release-epoch.schema.json`
- Three books: `sk-router.{operator-book.yaml,structure-book.md,wire-book.yaml}`

```router-manifest
{
  "id": "sk-router",
  "version": "2.0.0",
  "capabilities": ["l0-route", "l1-metadata-resolve", "progressive-disclosure", "release-epoch-validate"],
  "effects": ["fs.read"],
  "operations": {
    "resolve-task": {"description": "Resolve task metadata to one or more L2 skill IDs without loading skill bodies.", "input": {"task": "string"}},
    "validate-layer-contract": {"description": "Fail closed on resident/L1/L2/L3 contract violations and invalid indexed bodies.", "input": {"index": "optional path"}},
    "validate-release-epoch": {"description": "Validate content-addressed release identity before rollout.", "input": {"epoch": "path"}}
  }
}
```
