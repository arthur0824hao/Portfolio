# BH-CNS Plugin Structure Book

module: bh-cns-plugin
type: structure-book
schema_version: 1
owner: finch
last_audited: 2026-05-25
tier: 1
parent_manifest: `.bh/modules/MANIFEST.yaml`

## Purpose

BH Central Nervous System plugin. Single skill-system package shared by all BH agents (Codex / OpenCode / Claude Code). Provides knowledge registry (IR + CS + terminology + role bundles) + cron registration + immune tests + consciousness routing + Discord adapter + neural pathway primitives.

## Module layout

```
Project/skills/skills/skill-system-bh-cns/
├── README.md                # plugin overview
├── SKILL.md                 # main agent-facing skill doc
├── SKILL.behavior.yaml      # behavior contract
├── SKILL.meta.yaml          # plugin metadata
├── SKILL.spec.yaml          # plugin spec / interface
├── bin/                     # CLI entry points
│   └── bh-cns               # main wrapper
├── docs/                    # plugin docs
├── modules/
│   ├── antigen/             # immune system antigen registry
│   ├── behavior/            # behavior schemas
│   ├── components/          # cross-cutting components
│   ├── consciousness/       # routing / agent definitions
│   ├── cron/                # cron daemon module
│   ├── discord-adapter/     # Discord I/O
│   ├── knowledge/           # IR/CS/terminology registries
│   └── neural/              # nerve primitives
├── registry/
│   ├── antigen/             # active antigen state
│   ├── behavior/            # behavior pin
│   ├── components/          # component registry
│   ├── consciousness/       # agent live routing
│   ├── cron/                # state.yaml + discovered.yaml
│   ├── discord-adapter/     # Discord auth state
│   ├── hooks/               # cross-runtime hook registry and bounded lifecycle metadata
│   ├── knowledge/           # legacy IR cache / canonical CS and terminology YAML
│   └── neural/              # nerve registry
├── tests/                   # plugin-level tests
└── bh-cns-plugin.{operator-book.yaml, structure-book.md, wire-book.yaml}  # this 三書
```

## Knowledge layer

```mermaid
graph LR
    IR[IRON_RULES.md<br/>canonical IR]
    CS[common_sense.yaml<br/>弱版 IR]
    Term[terminology.yaml<br/>Arthur-approved 詞彙]
    Roles[role_bundles.yaml<br/>per-role memory subset]

    SessionStart[Agent SessionStart]
    Bootstrap[BH-CNS bootstrap]
    Inject[Inject knowledge to agent]
    Memory[Memory rebuild]

    SessionStart --> Bootstrap
    Bootstrap --> IR
    Bootstrap --> CS
    Bootstrap --> Term
    Bootstrap --> Roles
    IR --> Inject
    CS --> Inject
    Term --> Inject
    Roles --> Inject
    Inject --> Memory
```

## Cron registry layer

```mermaid
graph TD
    SysCron[system crontab<br/>SINGLE entry: keep bh-engine alive<br/>(today: bh-cns-keepalive)]
    Daemon[bh-cns daemon module]
    StateYaml[registry/cron/state.yaml<br/>BH.cron.* registrations]
    DiscoveredYaml[registry/cron/discovered.yaml<br/>actual runtime state]
    BareNerve[Bare nerve detection]
    Antigen[antigen warning]

    SysCron --> Daemon
    Daemon --> StateYaml
    Daemon -.->|periodic| DiscoveredYaml
    StateYaml -.->|diff| DiscoveredYaml
    DiscoveredYaml -.->|drift| BareNerve
    BareNerve --> Antigen
```

## Cross-agent compatibility

```mermaid
graph TD
    Codex[Codex agent]
    OpenCode[OpenCode agent]
    CC[Claude Code agent]
    Plugin[BH-CNS plugin]
    Knowledge[shared IR/CS/terminology]
    Immune[shared immune tests]

    Codex --> Plugin
    OpenCode --> Plugin
    CC --> Plugin
    Plugin --> Knowledge
    Plugin --> Immune
```

## Source of truth

| component | path | purpose |
|---|---|---|
| IR canonical | `.bh/policies/IRON_RULES.md` | sole primary authority; `registry/knowledge/iron_rules.yaml` is a legacy cache, not an upstream policy source |
| CS canonical | `registry/knowledge/common_sense.yaml` | weaker rules layer |
| Terminology | `registry/knowledge/terminology.yaml` | Arthur-approved domain terms |
| Role bundles | `registry/knowledge/role_bundles.yaml` | per-role memory subset (Wren=Work, Lark=EP, etc.) |
| Cron state | `registry/cron/state.yaml` | BH.cron.* declarative |
| Cron discovered | `registry/cron/discovered.yaml` | runtime reconcile state |
| Hook registry | `registry/hooks/registry.yaml` | event/platform/cortex selection, timeout, fail-mode, and implementation-core metadata |
| Behavior contract | `SKILL.behavior.yaml` | plugin behavior spec |

## Test / CI

- `bash .bh/scripts/bh-immune.sh` full sweep (plugin provides nerve/cron/memory/inbox/icd/gpd/skill module tests)
- `python3 -c 'import yaml; [yaml.safe_load(open(f)) for f in glob.glob("registry/knowledge/*.yaml")]'`
- `tests/` directory has plugin-specific test suite

## Lineage notes

- 2026-04-24 Wren IR→BH-CNS migration: IR loaded from registry/knowledge/iron_rules.yaml (M1-M5 schema + sync); historical wiring only, superseded as authority by canonical `.bh/policies/IRON_RULES.md`.
- 2026-05-07 Arthur directive: MCP deprecated, BH-CNS plugin-direct only (no mcp__bh-cns__* calls)
- 2026-05-25 Finch: 三書 backfill per Finch-80 Q3=A + BH.Module.OnboardingCompleteness Q3 Tier-1 backfill
