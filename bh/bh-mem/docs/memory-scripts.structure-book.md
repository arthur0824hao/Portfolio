# memory-scripts — Structure Book

owner: finch
last_audited: 2026-05-26
tier: 2
purpose: thin shell wrapper layer for BH memory ops; delegates to memory-backend mem.py

---

## 1. Scope

Wrapper scripts that other BH code calls for memory ops:
- `bh-memory.sh` — main CLI (status/search/store/list/metabolism-plan)
- `memory-dream.{sh,py}` — autonomic dream cycle consolidation
- `bh-memory-tag-validate.{sh,py}` — tag canon enforcement
- `skill-cache-query.sh` — fast skill cache lookup

Backend (PG `Work-memory` database + `mem.py` CLI) is a **separate module** (`memory-backend`, tier-2). This module is the cognitive surface; backend is the substrate.

`bh-memory.sh` owns interpreter selection: explicit `BH_PYTHON`, then
`$HOME/miniconda3/bin/python3`, then PATH `python3`. The backend imports
`datetime.UTC`; a caller with a conda-less PATH must not fall through to Python 3.10
because a different host's hardcoded interpreter is absent. This does not change
the backend's PG route, principal selection or write authority.

**NOT in scope**: PG schema / SQL ops (backend); inbox messages (callosum); ICD note content (separate module).

---

## 2. Module layout

```
.bh/scripts/memory/
├── bh-memory.sh                — main CLI wrapper
├── memory-dream.{sh,py}         — dream cycle consolidation
├── bh-memory-tag-validate.{sh,py} — tag canon lint
└── skill-cache-query.sh         — fast skill lookup

Backend (in separate module memory-backend):
Project/BH-skills/skills/system/skill-system-memory/
├── mem.py                       — Python CLI
├── init.sql                     — PG schema
├── hooks/                       — bootstrap hooks
└── mcp/                         — (deprecated MCP layer)
```

---

## 3. Wrapper → Backend architecture

```mermaid
graph TD
    Caller[Agent script] --> Wrapper[bh-memory.sh]
    Wrapper --> Backend[mem.py memory-backend]
    Backend --> PG[PG Work-memory schema]
    Caller --> Dream[memory-dream.sh]
    Dream --> Backend
    Dream --> DreamLog[sentinel-log/memory-dream/]
    Caller --> TagValidate[bh-memory-tag-validate.sh]
    TagValidate --> Backend
    Caller --> SkillCache[skill-cache-query.sh]
    SkillCache --> Backend
```

## 4. Memory store sequence

```mermaid
sequenceDiagram
    participant Agent
    participant Wrapper as bh-memory.sh store
    participant Backend as mem.py
    participant PG as PG Work-memory
    Agent->>Wrapper: bh memory store --type X --category Y --content "..."
    Wrapper->>Backend: owner PGUSER (BH_MEMORY_WRITE_PGUSER or arthur0824hao)
    Backend->>PG: INSERT INTO agent_memories ...
    PG-->>Backend: id 12345
    Backend-->>Wrapper: id 12345 scope X db Y
    Wrapper-->>Agent: ok stored id=12345
```

## 5. Memory dream cycle

```mermaid
graph LR
    Cron[BH.cron.memory-dream] --> DreamSh[memory-dream.sh]
    DreamSh --> Read[mem.py scan recent]
    Read --> Detect[detect dedup candidates]
    Detect --> Decay[decay scoring]
    Decay --> Queue[append dedup-review-queue.jsonl]
    Decay --> Promote[promote frequent recalls]
    Promote --> Latest[overwrite latest.json]
    Queue --> ArthurReview[Arthur reviews periodically]
```

---

## 6. Source of truth

| concern | file / cmd |
|---|---|
| how to use | `memory-scripts.operator-book.yaml` |
| internal wires | `memory-scripts.wire-book.yaml` |
| backend implementation | `memory-backend` module (Project/BH-skills/skills/system/skill-system-memory/) |
| IR governance | `IR-memory-discipline` in `.bh/policies/IRON_RULES.md` |

## 7. Config + CI

- bh-immune.sh tests: `memory status-check` / `memory tag-canon`
- bh-cns cron registry schedules memory-dream periodically
- IR-memory-discipline: any find/verify/clarify/gather operation MUST `bh-memory.sh search` first

## 8. Revision log

- 2026-10-01 Raven: bh-memory.sh verdict hint and skill-cache-query.sh connect via `lib/workmem_pg.py` (this host's own Work-memory PG, mem68464).

- 2026-05-26 Finch: 三書 substance fill (P-Finch-84 Q3=A batch1 module 5 of 5).
- Wrapper layer existed since 2026-04-23 (MCP→plugin-direct migration).
- Backend in separate module memory-backend (also tier-2; 三書 paired).

## 9. Seat store 的 database seam

`bh-memory.sh store` 在 resolved seat 取得 INSERT 後，帶該 role 的 exact passfile
執行原有 `mem.py` consumer。Database 的 `store_memory()` 以原始 login `session_user`
授權與歸因；definer owner、`current_user` 與 payload `p_agent_id` 都不是 seat 身分。
跨席 dedupe 只有 access tracking；own dedupe 的 bump/tags 與新 embedding 保留。
Schema、function ACL、tag trigger 及 rollback 由 `.bh/db` 三書描述；Main source、
live migration、paused model 真消費各自驗收，不以 private fixture 互相替代。

## 10. Help 的純說明邊界

`bh-memory.sh` 在 `store`／`search` argv 含 `-h` 或 `--help` 時，先 `exec` 真正
`mem.py` parser；不進 PG route、seat INSERT probe、identity/access log 或 memory-id
postprocessing。Help 沒有 memory id，不應被 `_tc_id` grep 當成失敗。
`tag` 系列仍走原 `dream-agent-tag.py`，不借 backend 的 parser 取代其合約。


