# BH-CNS Architecture

本文件是 BH-CNS 結構書；操作細節仍以 registry 與 executable scripts 為準。

## Nine Modules

| Module | Responsibility | Source of truth |
| --- | --- | --- |
| daemon | 單一 keepalive 入口與 `BH.cron.*` module tick/list/start/stop | `.tkt/scripts/bh-cns-daemon.sh`, `Project/BH-CNS/config/cron-registry.json` |
| memory | Work-memory plugin-direct nerve、metabolism、lifecycle wrapper | `.tkt/scripts/bh-memory.sh`, `Project/skills/skills/skill-system-memory/scripts/mem.py` |
| neural | 已登記神經與 runtime contract；裸神經先 warning，不硬擋 | `registry/neural/registry.yaml`, `.tkt/nerve-index.md` |
| immune | antigen registry、bare-nerve detector、fail-soft warning ledger | `registry/antigen/*.yaml`, `.tkt/scripts/bh-bare-nerve-detector.sh` |
| consciousness | harness CURRENT-SEATS 的 Agent 席位啟動與 compact-resume injection（注入器 persona-inject.sh） | `registry/consciousness/registry.yaml` |
| knowledge | common_sense、terminology、Arthur 不想重講的背景知識 | `registry/knowledge/common_sense.yaml`, `registry/knowledge/terminology.yaml` |
| behavior | 行為 registry、read gate、direct patch warning | `registry/behavior/*.yaml` |
| dispatch | WPT/WGA/inbox route，不再派 legacy limb/opencode | `.tkt/sentinel-state/aster-active-plans.tsv`, `.tkt/scripts/workbench-autonomic-governor.py` |
| workbench | Arthur TUI surface，讀 state/cache，不手寫 statusbar | `.tkt/scripts/workbench-panel.py`, `.tkt/scripts/workbench-state.py` |

## Data Flow

1. 每台主機只有一條 system cron，唯一職責是讓 bh-engine 活著（防風暴、fail-closed、重試間隔遞增；mem68432）。
2. 所有 BH 排程都是 bh.cron 條目（`bh cron-registry`），由 bh-engine 執行；bh-engine 停則所有 BH 排程停。過渡期由 `bh-cns-keepalive` 驅動 `bh-cns-cron-dispatcher.py`。
3. WAG pulse 與 inbox 已代謝（mem68367）；派工改走 WPT + Thread + `herdr agent prompt`。
4. Workbench 讀 WPT、Thread 感測與 statusbar generated output，提供 Arthur 視角。
5. Immune detector 對 system crontab、`.tkt/scripts`、hook/registry 差異產生 warning antigen。
6. Memory-first 決策落 Work-memory，再改 WPT/registry/code。

## Source Of Truth Table

| Truth | Canonical path |
| --- | --- |
| WPT rows | `.tkt/sentinel-state/aster-active-plans.tsv` |
| WGA/WAG state | `.tkt/sentinel-state/workbench-autonomic-governor.json` |
| BH cron registry | `Project/BH-CNS/config/cron-registry.json` |
| Runtime surfaces | `Project/BH-CNS/config/runtime-surfaces.json` |
| Consciousness bootstrap | `Project/BH-skills/skills/system/skill-system-bh-cns/registry/consciousness/registry.yaml` |
| Role memory tiers | `Project/skills/skills/skill-system-bh-cns/registry/consciousness/role_bundles.yaml` |
| Neural registry | `Project/skills/skills/skill-system-bh-cns/registry/neural/registry.yaml` |
| Immune antigen runtime | `Project/skills/skills/skill-system-bh-cns/registry/antigen/state.yaml` |
| Common sense / terminology | `Project/skills/skills/skill-system-bh-cns/registry/knowledge/` |

## Work-memory ER Schema

Work-memory 是 PostgreSQL substrate；`episodic`、`procedural`、`semantic` 是 `agent_memories.memory_type` enum 值，不是三張獨立表。主搜尋路徑同時保留 FTS、trigram、tag/jsonb 與 pgvector：

- FTS: `agent_memories.search_vector` + `idx_am_fts`
- pgvector: `agent_memories.embedding`, `agent_memories.embedding_1536`, `idx_am_embedding_hnsw`
- fuzzy text: `idx_am_trgm_title`, `idx_am_trgm_body`
- lifecycle: `deleted_at` soft delete, `memory_audit` 變更紀錄, `memory_access_events` access telemetry

```mermaid
erDiagram
  agent_memories {
    bigint id PK
    timestamptz created_at
    timestamptz updated_at
    timestamptz accessed_at
    memory_type memory_type "episodic|procedural|semantic"
    varchar category
    varchar subcategory
    text_array tags
    text title
    text content
    text content_hash
    jsonb metadata
    varchar agent_id
    varchar session_id
    varchar user_id
    numeric importance_score
    integer access_count
    numeric relevance_decay
    tsvector search_vector
    vector embedding
    vector embedding_1536
    timestamptz deleted_at
  }

  memory_links {
    bigint source_id PK,FK
    bigint target_id PK,FK
    varchar link_type PK
    numeric strength
    timestamptz created_at
  }

  memory_access_events {
    bigint id PK
    bigint memory_id FK
    timestamptz accessed_at
    varchar access_type
    boolean meaningful
    varchar actor_id
    varchar session_id
    jsonb metadata
  }

  memory_audit {
    bigint id PK
    bigint memory_id FK
    varchar action
    jsonb old_value
    jsonb new_value
    varchar actor_id
    varchar session_id
    timestamptz changed_at
  }

  agent_tasks {
    bigint id PK
    text task_key UK
    text title
    text description
    task_status status
    smallint priority
    varchar assignee
    varchar created_by
    timestamptz created_at
    timestamptz updated_at
    timestamptz closed_at
    timestamptz deleted_at
    jsonb metadata
  }

  task_memory_links {
    bigint task_id PK,FK
    bigint memory_id PK,FK
    text link_type PK
    timestamptz created_at
  }

  task_links {
    bigint id PK
    bigint from_task_id FK
    bigint to_task_id FK
    task_link_type link_type
    jsonb metadata
    timestamptz created_at
  }

  working_memory {
    integer id PK
    varchar session_id UK
    varchar agent_id
    integer sequence_num UK
    varchar role
    text content
    jsonb metadata
    timestamptz created_at
    timestamptz expires_at
  }

  agent_memories ||--o{ memory_links : source
  agent_memories ||--o{ memory_links : target
  agent_memories ||--o{ memory_access_events : accessed
  agent_memories ||--o{ memory_audit : audited
  agent_memories ||--o{ task_memory_links : cited_by
  agent_tasks ||--o{ task_memory_links : cites
  agent_tasks ||--o{ task_links : from_task
  agent_tasks ||--o{ task_links : to_task
```

## Cross Links

- 操作書: `Project/BH-CNS/contract.md`
- 接線書: `Project/skills/skills/skill-system-bh-cns/registry/neural/registry.yaml`
- Cron registry: `Project/skills/skills/skill-system-bh-cns/registry/cron/registry.yaml`
- Behavior registry: `Project/skills/skills/skill-system-bh-cns/registry/behavior/registry.yaml`
