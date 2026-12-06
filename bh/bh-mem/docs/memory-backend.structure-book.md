# memory-backend — Structure Book

owner: finch
last_audited: 2026-07-23
tier: 2
purpose: PG `Work-memory` database + `mem.py` Python CLI = canonical BH memory storage layer

---

## 1. Scope

Stores all persistent memory for BH consciousness (Wren/Aster/Finch/Lark + Arthur facts/feedback/project/reference). Wrapper layer at `.bh/scripts/memory/` (separate module `memory-scripts`) delegates here.

**NOT in scope**: ephemeral session state (tmux scrollback); ICD content (separate pipeline); auto-memory leaves (separate `.claude/projects/.../memory/` filesystem).

---

## 2. Module layout

```
Project/skills/skills/skill-system-memory/
├── scripts/mem.py                — Python CLI (status/search/show/get/store/list/metabolism-plan); real
│                                    location is under scripts/, NOT the skill root (corrected 2026-07-26)
├── init.sql                      — PG schema definition (agent_memories table; skill root, NOT scripts/)
├── SKILL.md                      — skill description (memory operator skill)
├── SKILL.behavior.yaml           — canonical taxonomy (tags / categories)
├── SKILL.meta.yaml               — skill metadata
├── SKILL.spec.yaml               — formal spec
├── ans-myelin-bridge-contract.yaml — myelin loop integration spec
├── close-report-ingestion-runbook.md — close-report → memory routine
├── hooks/                        — SessionStart bootstrap (IR + persona inject)
├── artifacts/                    — cached responses / dream outputs
└── mcp/                          — DEPRECATED 2026-05-07 (do not extend)
```

---

## 3. Backend architecture

```mermaid
graph TD
    Wrapper[bh-memory.sh] -->|subprocess argv| MemPy[mem.py CLI]
    MemPy --> PG[(PG Work-memory)]
    PG -->|read| Schema[agent_memories table, init.sql]
    MemPy -->|search fusion| BM25[BM25 score]
    MemPy --> Trigram[trigram match]
    MemPy --> Recency[recency RRF]
    BM25 --> RRF[Reciprocal Rank Fusion]
    Trigram --> RRF
    Recency --> RRF
    RRF --> Result[ranked rows]
    Hooks[hooks/SessionStart] --> PG
    Hooks --> Inject[IR + CS + persona injection]
```

## 4. Memory store sequence

```mermaid
sequenceDiagram
    participant Caller as agent caller
    participant Wrapper as bh-memory.sh
    participant MemPy as mem.py
    participant PG
    Caller->>Wrapper: store --type X --category Y --content
    Wrapper->>MemPy: argv to subprocess
    MemPy->>PG: INSERT INTO agent_memories
    PG-->>MemPy: id NNNNN
    MemPy-->>Wrapper: ok id NNNNN scope X db Y
    Wrapper-->>Caller: stdout
```

## 5. SessionStart hook flow

```mermaid
graph LR
    SessionStart[claude-code SessionStart hook] --> Bootstrap[hooks bootstrap.sh]
    Bootstrap --> ReadIR[mem.py read IR]
    Bootstrap --> ReadPersona[mem.py read role-bundle]
    Bootstrap --> InjectContext[inject into agent context]
    InjectContext --> Agent[agent ready]
```

---

## 6. Pending fallback replay topology

```mermaid
flowchart LR
    Pending[.memory/pending/*.json] --> Validate[cmd_flush per-record prevalidation]
    Validate -->|valid| Store[store_memory / PG content_hash dedup]
    Store -->|cleanup succeeds| Done[remove pending source]
    Store -->|cleanup fails| Retry[retain unchanged source for idempotent replay]
    Validate -->|invalid| Quarantine[.memory/quarantine/payload.json]
    Quarantine --> Receipt[payload.json.error.txt: source + SHA-256 + error]
    Receipt --> Continue[continue later records]
    Receipt -->|cannot persist| Stop[fail closed: no later replay]
```

The pending payload is never normalized or silently repaired in place.  A valid retry keeps the same content-hash identity; an invalid payload is preserved byte-for-byte alongside a durable receipt.  This isolates a poison record without losing the forensic source or head-of-line blocking valid work.

## 7. Source of truth

| concern | file / cmd |
|---|---|
| how to use | `memory-backend.operator-book.yaml` |
| internal wires | `memory-backend.wire-book.yaml` |
| schema | `init.sql` |
| wrapper layer | `memory-scripts` module (`.bh/scripts/memory/`) |
| IR governance | `IR-memory-discipline` + `IR-icd-conclusion-as-behavior` |
| MCP deprecation note | 2026-05-07 Arthur directive — all plugin-direct |

## 8. Config + CI

- PG host/auth via env (PGHOST / PGUSER / PGPASSWORD / PGDATABASE)
- hooks/ runs on SessionStart automatically
- bh-immune.sh memory tests: `memory status-check` / `memory schema-version`
- fallback replay regression: `scripts/test_flush_poison_quarantine.py` covers prevalidation, malformed JSON, durable receipt rollback, later-item continuity, and content-hash replay continuity

## 9. Revision log

- 2026-07-26 Finch (`Finch.BH.MemoryThreeBookRuntimePathTruthRepair.20260726`): corrected three real
  drifts found by fresh path-existence/schema audit — (1) `mem.py`'s real location is
  `scripts/mem.py`, not the skill root; (2) the primary table is `agent_memories`, not a bare
  `memories` table, in every diagram/reference across all three books; (3) removed a false
  "rows immutable, update=new row+supersede" invariant this module's operator-book and
  wire-book both carried — the live `mem.py` source does real in-place `UPDATE agent_memories`.
- 2026-07-23 Aster: pending flush Q1=B fail-safe contract—per-record prevalidation, byte-preserving quarantine + SHA-256 receipt, receipt-durability-only batch fail-closed, content-hash retry semantics.
- 2026-05-26 Finch: 三書 substance fill (P-Finch-84 Q3=A batch1 module 6 / paired with memory-scripts wrapper).
- 2026-05-07 Arthur: MCP deprecated; plugin-direct mem.py only.
- 2026-04-23 multi-tier injection design (IR / CS / role-bundle / general).
